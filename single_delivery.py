# -*- coding: utf-8 -*-
"""v466 单指数报告统一交付 profile（MVP，独立于 atlas 交付协议）。

单指数报告历史路径是 ``reports/``（扁平、无独立审计/无 seal）；本模块提供
**独立 profile**，不改变 atlas 的 ``reports_atlas/<day>/`` 与既有 seal：

* 受管目录：``reports_single/<area>/<code>/<day>/``
* ``report_key``：``single/<area>/<code>/<day>``
* 生产器只构建工件与 ``generation_manifest.json``；唯一签发者是 ``single_audit``：
  1. 对 manifest 的同一批字节做哈希闭包/路径/角色/TOCTOU/计数等校验；
  2. 在临时目录重放 ``single_report_audit.audit_single``（不改写冻结的
     ``single_audit_report_*.json``），要求重放通过且检查集与冻结审计报告一致；
  3. 若存在 ``single_oracle_audit.json``（或 ``number_manifest.oracle_audit``
     声明），做 fail-closed 校验：schema、passed/ok、全部 checks、无
     unsupported/uncovered、manifest/inputs/oracle 哈希与当前字节绑定；
  4. 若存在冻结输入 ``single_oracle_inputs_*.json.gz``，校验 gzip/JSON/schema/绑定；
  5. v>=466 强制 display_manifest/birth_certificates；v>=467 再强制 P1a raw
     ledger、archive manifest 与官方 calendar provenance（更旧版本才允许显式 skip）；
  6. 全部通过才写 ``audit_report.json``、``seal.json`` 与初始
     ``delivery_state.json``；任一失败只写 ``audit_failure.json`` 并移除旧 seal。

``finalize_single_report`` 复用 ``report_delivery`` 的只读 generation 快照/原子
发布与 ``GenerationGuard``，在快照上独立审计签发后换入 live，再调用
``anchor_manager.anchor_generation``（本地账本/已配置外部锚，绝不主动联网）。
``verify_single_report`` 是单 profile 的专用验证入口（hash 闭包 + 独立重放 +
锚当前状态 + delivery_state 一致性），不复用 atlas 专用的
``report_verify.verify_detail``。

用法（调用方负责把单指数产物写入 ``out_dir``，本模块不回调 run.py/analyze.py）::

    out = single_delivery.single_out_dir(root, area, code, day)
    guard = single_delivery.begin_single_build(root, out) if (out / "seal.json").exists() else None
    res = single_delivery.finalize_single_report(root, out, area, code, day, guard=guard)
    if res["passed"] and not res.get("rolled_back"):
        if guard is not None:
            guard.commit()
    else:
        if guard is not None:
            guard.abort()
    detail = single_delivery.verify_single_report(root, out)

也可以只调用 ``build_single_manifest`` + ``single_audit`` 做两阶段签发；
``single_audit`` 是唯一写 seal 的入口。hygiene/iia_cleanup 尚未接入该 profile
（见交付说明）。
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from typing import Any, Iterable, Mapping

import p1a_raw_receipts as PR
import report_contract as C
import report_delivery

SINGLE_AUDITOR_ID = "single_delivery/v466-independent-readonly-issuer"
SINGLE_AUDIT_VERSION = "single_delivery/v466"
SCHEMA_SINGLE_ORACLE_AUDIT = "iia-single-oracle-audit/1"
SCHEMA_SINGLE_ORACLE_EVIDENCE = "iia-single-oracle-evidence/1"
SCHEMA_SINGLE_ORACLE_INPUTS = "iia-single-oracle-inputs/1"
SCHEMA_SINGLE_AUDIT_REPORT = "iia-single-audit-report/1"
TEST_INPROCESS_ENV = "IIA_SINGLE_AUDIT_INPROCESS_FOR_TESTS"
#: 旧 profile 兼容上限；显式版本门槛，不能用“缺文件就 skip”替代。
LEGACY_SINGLE_VERSION_MAX = 465
P0_REQUIRED_FROM = 466
P1A_REQUIRED_FROM = 467

PROTOCOL_NAMES = frozenset({
    C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME, C.MANIFEST_NAME,
    C.DELIVERY_STATE_NAME, C.ANCHOR_RECEIPT_NAME, C.BUILDING_NAME,
})
SKIP_DIRS = frozenset({"__pycache__"})

_AREA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_DAY_RE = re.compile(r"^\d{8}$")


def _manifest_version_number(manifest: Mapping[str, Any]) -> int | None:
    """只接受纯数字（可带点后缀）的 manifest.version；未知值按新版 fail-closed。"""
    raw = manifest.get("version")
    if not isinstance(raw, str):
        return None
    m = re.match(r"^\s*(\d+)(?:\.\d+)*\s*$", raw)
    return int(m.group(1)) if m else None


def _version_at_least(manifest: Mapping[str, Any], minimum: int) -> bool:
    """未知/异常版本按最新版要求全套证据；只有明确数字且低于门槛才走旧兼容。"""
    ver = _manifest_version_number(manifest)
    if ver is None:
        return True
    return ver >= minimum


# ---------------------------------------------------------------------------
# 路径 / 基础工具
# ---------------------------------------------------------------------------

def _valid_area(v: Any) -> bool:
    return isinstance(v, str) and bool(_AREA_RE.fullmatch(v))


def _valid_code(v: Any) -> bool:
    return (isinstance(v, str) and bool(_CODE_RE.fullmatch(v))
            and v not in (".", "..") and not v.endswith(".") and len(v) <= 64)


def _valid_day(v: Any) -> bool:
    if not isinstance(v, str) or not _DAY_RE.fullmatch(v):
        return False
    try:
        dt.datetime.strptime(v, "%Y%m%d")
        return True
    except ValueError:
        return False


def _validate_coords(area: Any, code: Any, day: Any) -> tuple[str, str, str]:
    area_s, code_s, day_s = str(area), str(code), str(day)
    if not (_valid_area(area_s) and _valid_code(code_s) and _valid_day(day_s)):
        raise ValueError(f"单指数坐标非法：area={area!r} code={code!r} day={day!r}")
    return area_s, code_s, day_s


def _report_key(area: str, code: str, day: str) -> str:
    return f"{C.SINGLE_PROFILE}/{area}/{code}/{day}"


def _is_plain_name(name: Any) -> bool:
    return (isinstance(name, str) and bool(name) and name not in (".", "..")
            and "/" not in name and "\\" not in name and "\x00" not in name
            and ":" not in name and not name.endswith("."))


def single_out_dir(root: pathlib.Path, area: str, code: str, day: str) -> pathlib.Path:
    """返回受管单指数交付目录 ``root/reports_single/<area>/<code>/<day>``。"""
    root = pathlib.Path(root).resolve()
    area, code, day = _validate_coords(area, code, day)
    rel = f"{C.SINGLE_REPORTS_DIR}/{area}/{code}/{day}"
    candidate = C.safe_relpath(root, rel)
    if candidate is None:
        raise RuntimeError(f"单指数受管路径非法或包含链接：{rel}")
    return candidate


def _coords_from_out(root: pathlib.Path, out: pathlib.Path) -> tuple[str, str, str] | None:
    try:
        rel = pathlib.Path(out).resolve().relative_to(pathlib.Path(root).resolve())
    except (ValueError, OSError):
        return None
    parts = rel.parts
    if len(parts) != 4 or parts[0] != C.SINGLE_REPORTS_DIR:
        return None
    area, code, day = parts[1], parts[2], parts[3]
    if not (_valid_area(area) and _valid_code(code) and _valid_day(day)):
        return None
    return area, code, day


def _iter_bundle_files(out_dir: pathlib.Path) -> list[tuple[str, pathlib.Path]]:
    """递归枚举 out_dir 下所有非协议文件（相对 out_dir 的 POSIX 路径），拒绝链接。"""
    out_dir = pathlib.Path(out_dir)
    rows: list[tuple[str, pathlib.Path]] = []
    for base, dirs, files in os.walk(out_dir, topdown=True, followlinks=False):
        base_p = pathlib.Path(base)
        keep: list[str] = []
        for d in dirs:
            dp = base_p / d
            if C.is_link_like(dp):
                raise RuntimeError(f"单指数目录包含符号链接/联接：{dp}")
            if d in SKIP_DIRS:
                continue
            keep.append(d)
        dirs[:] = sorted(keep)
        for f in sorted(files):
            p = base_p / f
            if C.is_link_like(p):
                raise RuntimeError(f"单指数目录包含符号链接/联接：{p}")
            if p.suffix.lower() == ".pyc":
                continue
            rel = p.relative_to(out_dir).as_posix()
            if "/" not in rel and rel in PROTOCOL_NAMES:
                continue
            if f.endswith(".tmp") or f.startswith(".snapshot-"):
                continue
            rows.append((rel, p))
    rows.sort(key=lambda x: x[0])
    return rows


def _find_report(out_dir: pathlib.Path) -> pathlib.Path:
    htmls = sorted(p for p in out_dir.iterdir()
                   if p.is_file() and p.suffix.lower() == ".html" and not C.is_link_like(p))
    if len(htmls) == 1:
        return htmls[0]
    dated = [p for p in htmls if "_分析报告_" in p.name]
    if len(dated) == 1:
        return dated[0]
    raise RuntimeError(f"单指数最终报告数量异常：{len(dated) if dated else len(htmls)}")


def _add_check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> bool:
    row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    row.update(extra)
    checks.append(row)
    return bool(ok)


def _empty_like(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, bool):
        return v is False
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, (str, bytes, list, tuple, dict, set)):
        return len(v) == 0
    return False


def _write_json_atomic(path: pathlib.Path, obj: Any, *, readonly: bool = True) -> None:
    if path.exists():
        C.set_readonly(path, False)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    os.replace(tmp, path)
    if readonly:
        C.set_readonly(path, True)


def _write_single_failure(out: pathlib.Path, report: dict[str, Any]) -> None:
    """失败只写 audit_failure.json；移除旧 audit_report/seal，绝不签发/保留 seal。"""
    for name in (C.AUDIT_NAME, C.SEAL_NAME):
        p = out / name
        if p.exists():
            C.set_readonly(p, False)
            try:
                p.unlink()
            except OSError:
                pass
    fp = out / C.AUDIT_FAILURE_NAME
    if fp.exists():
        C.set_readonly(fp, False)
    fp.write_bytes(C.canonical_bytes(report))
    C.set_readonly(fp, True)


# ---------------------------------------------------------------------------
# 受管工件校验
# ---------------------------------------------------------------------------

def _has_top_role(roles: Iterable[str], prefix: str, suffix: str) -> bool:
    for role in roles:
        if not isinstance(role, str) or not role.startswith("single/" + prefix):
            continue
        rest = role[len("single/"):]
        if "/" not in rest and rest.endswith(suffix):
            return True
    return False


def _validate_single_artifact_entries(root: pathlib.Path, area: str, code: str, day: str,
                                      report_rel: str, entries: Any,
                                      *, include_manifest_role: bool = False) -> list[str]:
    """校验单 profile 的 artifact 条目结构、role/path 映射与必需核心工件。"""
    if not isinstance(entries, list):
        return ["artifacts 不是列表"]
    errors = C.validate_artifact_entries(root, entries, required_roles=())
    prefix = f"{C.SINGLE_REPORTS_DIR}/{area}/{code}/{day}/"
    roles: set[str] = set()
    for i, a in enumerate(entries):
        if not isinstance(a, Mapping):
            continue
        role = a.get("role")
        rel = a.get("path")
        if isinstance(role, str):
            roles.add(role)
        if not isinstance(rel, str):
            continue
        if rel == report_rel:
            errors.append("最终报告不应同时列入 artifacts")
        if not rel.startswith(prefix):
            errors.append(f"artifact[{i}] 不在受管单指数目录：{rel!r}")
            continue
        suffix = rel[len(prefix):]
        if not suffix:
            errors.append(f"artifact[{i}] 路径为空")
            continue
        if role != "single/" + suffix:
            errors.append(f"artifact[{i}] role 与路径不符：{role!r} != 'single/{suffix}'")
    if include_manifest_role:
        if C.SINGLE_MANIFEST_ROLE not in roles:
            errors.append(f"缺少必需角色：{C.SINGLE_MANIFEST_ROLE}")
    elif C.SINGLE_MANIFEST_ROLE in roles:
        errors.append("manifest.artifacts 不应自含 generation_manifest")
    if "single/number_manifest.json" not in roles:
        errors.append("缺少必需角色：single/number_manifest.json")
    if not _has_top_role(roles, "single_oracle_evidence_", ".json"):
        errors.append("缺少 single_oracle_evidence_*.json 工件")
    if not _has_top_role(roles, "single_audit_report_", ".json"):
        errors.append("缺少 single_audit_report_*.json 工件")
    return errors


# ---------------------------------------------------------------------------
# 构建 manifest
# ---------------------------------------------------------------------------

def build_single_manifest(root: pathlib.Path, out_dir: pathlib.Path,
                          area: str, code: str, day: str, *,
                          guard: "report_delivery.GenerationGuard | None" = None,
                          build_id: str | None = None) -> dict[str, Any]:
    """写单指数 ``generation_manifest.json``（生产器侧，不签 seal/audit）。

    自动收编 out_dir 内所有非协议文件（含 CSV/display_manifest/birth_certificates/
    single_oracle_evidence/single_audit_report/冻结输入/single_oracle_audit/
    P1a raw ledger 等）；最终 HTML 单独进入 manifest.report 与 ``embedded``（空）。
    必含 number_manifest、single_oracle_evidence 与绑定当前内容的 passed
    single_audit_report；任一缺失抛 RuntimeError（不生成半成品 manifest）。
    """
    root = pathlib.Path(root).resolve()
    out_dir = pathlib.Path(out_dir).resolve()
    area, code, day = _validate_coords(area, code, day)
    rel_day = f"{C.SINGLE_REPORTS_DIR}/{area}/{code}/{day}"
    expected = C.safe_relpath(root, rel_day)
    if expected is None or out_dir != expected.resolve():
        raise RuntimeError("单指数 out_dir 必须是 reports_single/<area>/<code>/<day>/")
    if not out_dir.is_dir():
        raise RuntimeError(f"单指数交付目录不存在：{out_dir}")

    report = _find_report(out_dir)
    report_bytes = report.read_bytes()
    if not report_bytes:
        raise RuntimeError("单指数最终报告为空")
    report_bytes.decode("utf-8")  # 必须是 UTF-8 HTML
    prefix = rel_day + "/"
    report_rel = report.resolve().relative_to(root).as_posix()
    report_info = {"path": report_rel, "bytes": len(report_bytes),
                   "sha256": C.sha256_bytes(report_bytes)}

    artifacts: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    try:
        files = _iter_bundle_files(out_dir)
    except RuntimeError:
        raise
    report_name = report.name
    for rel, p in files:
        if rel == report_name:
            continue
        role = "single/" + rel
        if role in seen_roles:
            raise RuntimeError(f"artifact role 重复：{role}")
        seen_roles.add(role)
        artifacts.append({
            "role": role,
            "path": prefix + rel,
            "bytes": p.stat().st_size,
            "sha256": C.sha256_file(p),
        })
    artifacts.sort(key=lambda x: x["role"])
    roles = {a["role"] for a in artifacts}

    nm_path = out_dir / "number_manifest.json"
    if not nm_path.is_file() or C.is_link_like(nm_path):
        raise RuntimeError("缺少 number_manifest.json")
    nm_bytes = nm_path.read_bytes()
    try:
        nm = json.loads(nm_bytes.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"number_manifest.json 不可解析：{type(exc).__name__}") from exc
    if not isinstance(nm, dict):
        raise RuntimeError("number_manifest.json 不是 JSON 对象")
    nm_sha = C.sha256_bytes(nm_bytes)

    declared_files = nm.get("files")
    if not isinstance(declared_files, list) or not declared_files:
        raise RuntimeError("number_manifest.files 缺失或为空")
    for name in declared_files:
        if not _is_plain_name(name):
            raise RuntimeError(f"number_manifest.files 路径非法：{name!r}")
        if name == report_name:
            continue
        if ("single/" + name) not in roles:
            raise RuntimeError(f"number_manifest.files 声明的附件不在受管目录：{name}")
    if report_name not in declared_files:
        raise RuntimeError("number_manifest.files 未包含最终 HTML")

    ev_name = nm.get("oracle_evidence")
    if not _is_plain_name(ev_name):
        raise RuntimeError("number_manifest.oracle_evidence 缺失或路径非法")
    if ("single/" + str(ev_name)) not in roles:
        raise RuntimeError("single_oracle_evidence 文件缺失或未进入受管工件")
    ev_bytes = (out_dir / str(ev_name)).read_bytes()
    ev_sha = C.sha256_bytes(ev_bytes)

    def _declared(key: str) -> str | None:
        v = nm.get(key)
        if v in (None, ""):
            return None
        if not _is_plain_name(v):
            raise RuntimeError(f"number_manifest.{key} 路径非法")
        if ("single/" + str(v)) not in roles:
            raise RuntimeError(f"number_manifest.{key} 指向的文件缺失或未入清单：{v}")
        return str(v)

    oi_name = _declared("oracle_inputs")
    oa_name = _declared("oracle_audit")

    ar_candidates = sorted(
        role[len("single/"):] for role in roles
        if isinstance(role, str) and role.startswith("single/single_audit_report_")
        and role.endswith(".json") and "/" not in role[len("single/"):])
    if not ar_candidates:
        raise RuntimeError("缺少 single_audit_report_*.json")
    primary_ar: str | None = None
    for name in ar_candidates:
        try:
            obj = json.loads((out_dir / name).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if (isinstance(obj, dict) and obj.get("passed") is True
                and obj.get("manifest_sha256") == nm_sha
                and obj.get("evidence_sha256") == ev_sha):
            primary_ar = name
            break
    if primary_ar is None:
        raise RuntimeError("没有与当前 number_manifest/evidence 绑定的 passed single_audit_report")
    ar_sha = C.sha256_file(out_dir / primary_ar)

    ver_path = root / "VERSION"
    version = ver_path.read_text(encoding="utf-8").strip() if ver_path.is_file() else ""
    if not version:
        raise RuntimeError("缺少 VERSION，无法构建单指数交付清单")

    if build_id is None:
        bi_path = out_dir / "build_info.json"
        candidate_bid = ""
        if bi_path.is_file():
            try:
                candidate_bid = str(json.loads(bi_path.read_text(encoding="utf-8")).get("build_id") or "")
            except Exception:  # noqa: BLE001
                candidate_bid = ""
        if not candidate_bid:
            seed = {
                "profile": C.SINGLE_PROFILE,
                "report_key": _report_key(area, code, day),
                "version": version,
                "report_sha256": report_info["sha256"],
                "number_manifest_sha256": nm_sha,
                "single_oracle_evidence_sha256": ev_sha,
            }
            candidate_bid = C.sha256_bytes(C.canonical_json(seed).encode("utf-8"))[:12]
        build_id = candidate_bid
    build_id = str(build_id)
    if not build_id:
        raise RuntimeError("build_id 为空")

    data_cutoff = nm.get("data_through") if isinstance(nm.get("data_through"), str) else None
    if data_cutoff is None:
        try:
            ev_obj = json.loads(ev_bytes.decode("utf-8"))
            if isinstance(ev_obj, dict) and isinstance(ev_obj.get("as_of"), str):
                data_cutoff = ev_obj.get("as_of")
        except Exception:  # noqa: BLE001
            pass

    now = dt.datetime.now().astimezone()
    generation_id = f"{day}-{build_id}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
    supersedes = guard.supersedes_seal_sha256 if guard is not None else None
    embedded: dict[str, str] = {}
    root_sha = C.snapshot_root_sha256(report_info, embedded, artifacts)
    manifest: dict[str, Any] = {
        "schema": C.SCHEMA_MANIFEST,
        "profile": C.SINGLE_PROFILE,
        "producer": "single_delivery/v466",
        "generation_id": generation_id,
        "report_key": _report_key(area, code, day),
        "area": area,
        "code": code,
        "build_id": build_id,
        "version": version,
        "report_date": day,
        "data_cutoff": data_cutoff,
        "targets": {f"{area}/{code}": data_cutoff} if data_cutoff else {},
        "params_hash": "",
        "counts": None,
        "report": report_info,
        "embedded": embedded,
        "artifacts": artifacts,
        "input_snapshot_root_sha256": root_sha,
        "number_manifest_sha256": nm_sha,
        "single_oracle_evidence_file": str(ev_name),
        "single_oracle_evidence_sha256": ev_sha,
        "single_audit_report_file": primary_ar,
        "single_audit_report_sha256": ar_sha,
        "key_values_sha256": None,
        "claims_sha256": None,
        "supersedes_seal_sha256": supersedes,
        "anchor_requirement": "external_ci_attestation_or_signed_receipt",
        "created_at": now.isoformat(timespec="seconds"),
    }
    if oi_name is not None:
        manifest["single_oracle_inputs_file"] = oi_name
        manifest["single_oracle_inputs_sha256"] = C.sha256_file(out_dir / oi_name)
    if oa_name is not None or (out_dir / "single_oracle_audit.json").is_file():
        if (out_dir / "single_oracle_audit.json").is_file():
            manifest["single_oracle_audit_sha256"] = C.sha256_file(out_dir / "single_oracle_audit.json")
    for key, fname in (("display_manifest_sha256", "display_manifest.json"),
                       ("birth_certificates_sha256", "birth_certificates.json"),
                       ("p1a_raw_receipts_sha256", "p1a_raw_receipts.json"),
                       ("p1a_raw_archive_manifest_sha256", "p1a_raw_archive_manifest.json")):
        if ("single/" + fname) in roles:
            manifest[key] = C.sha256_file(out_dir / fname)

    mp = out_dir / C.MANIFEST_NAME
    tmp = out_dir / (C.MANIFEST_NAME + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    if mp.exists():
        C.set_readonly(mp, False)
    os.replace(tmp, mp)
    for p in [report] + [root / a["path"] for a in artifacts] + [mp]:
        if p.is_file():
            C.set_readonly(p, True)
    return manifest


# ---------------------------------------------------------------------------
# 独立审计（唯一签发者）
# ---------------------------------------------------------------------------

def run_single_checks(root: pathlib.Path, out_dir: pathlib.Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """执行单指数 profile 的全部强制检查（不写 out_dir 内任何文件）。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    checks: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {"root": root, "out": out, "checks": checks, "coverage": {}}
    coords = _coords_from_out(root, out)
    if coords is None:
        _add_check(checks, "profile.path", False,
                   error="out_dir 不是受管的 reports_single/<area>/<code>/<day>/")
        return checks, ctx
    area, code, day = coords
    prefix = f"{C.SINGLE_REPORTS_DIR}/{area}/{code}/{day}/"
    rk = _report_key(area, code, day)
    ctx.update({"area": area, "code": code, "day": day, "report_key": rk})

    mp = out / C.MANIFEST_NAME
    if not _add_check(checks, "manifest.present", mp.is_file() and not C.is_link_like(mp)):
        return checks, ctx
    try:
        manifest_bytes = mp.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("manifest 不是 JSON 对象")
    except Exception as exc:  # noqa: BLE001
        _add_check(checks, "manifest.parse", False, error=f"{type(exc).__name__}: {exc}")
        return checks, ctx
    ctx["manifest"] = manifest
    ctx["manifest_bytes"] = manifest_bytes
    ctx["manifest_sha256"] = C.sha256_bytes(manifest_bytes)
    try:
        ctx["manifest_rel"] = mp.resolve().relative_to(root).as_posix()
    except ValueError:
        ctx["manifest_rel"] = ""
    report_date = str(manifest.get("report_date") or "")
    schema_ok = (manifest.get("schema") == C.SCHEMA_MANIFEST
                 and manifest.get("profile") == C.SINGLE_PROFILE
                 and isinstance(manifest.get("generation_id"), str) and bool(manifest.get("generation_id"))
                 and isinstance(manifest.get("build_id"), str) and bool(manifest.get("build_id"))
                 and isinstance(manifest.get("version"), str) and bool(manifest.get("version"))
                 and report_date == day and manifest.get("area") == area and manifest.get("code") == code)
    _add_check(checks, "manifest.schema", schema_ok,
               **({} if schema_ok else {"error": "manifest schema/profile/generation_id/build_id/version/坐标不合法"}))
    key_ok = (manifest.get("report_key") == rk
              and manifest.get("report_key") ==
              f"single/{manifest.get('area')}/{manifest.get('code')}/{manifest.get('report_date')}")
    _add_check(checks, "manifest.report_key", key_ok,
               **({} if key_ok else {"error": f"report_key 应为 {rk}"}))
    # 版本门槛：真正旧版（<=465）保留 legacy；新版本（>=466/467）缺证据是失败，
    # 不允许通过“文件不存在则 skipped=True”把新证据降级成可选。
    _need_p0 = _version_at_least(manifest, P0_REQUIRED_FROM)
    _need_p1a = _version_at_least(manifest, P1A_REQUIRED_FROM)

    report_rel = str((manifest.get("report") or {}).get("path") or "")
    rp = C.safe_relpath(root, report_rel)
    raw = b""
    report_bad: list[str] = []
    if rp is None or not rp.is_file():
        report_bad.append("最终报告缺失或路径非法/链接")
    else:
        try:
            raw = rp.read_bytes()
        except OSError as exc:
            report_bad.append(f"最终报告不可读：{type(exc).__name__}")
        if not raw:
            report_bad.append("最终报告为空")
        rep_meta = manifest.get("report") if isinstance(manifest.get("report"), dict) else {}
        if len(raw) != rep_meta.get("bytes") or C.sha256_bytes(raw) != rep_meta.get("sha256"):
            report_bad.append("最终报告 bytes/sha256 与 manifest 不符")
        if not report_rel.startswith(prefix) or not report_rel[len(prefix):] or "/" in report_rel[len(prefix):]:
            report_bad.append("最终报告不在受管交付目录顶层")
    _add_check(checks, "report.hash", not report_bad,
               **({"bad": report_bad} if report_bad else {}))
    ctx["report_rel"] = report_rel
    ctx["report_bytes"] = raw
    report_name = pathlib.PurePosixPath(report_rel).name if report_rel else ""

    emb_raw = manifest.get("embedded")
    emb_ok = isinstance(emb_raw, dict) and not emb_raw
    _add_check(checks, "embedded.binding", emb_ok,
               **({} if emb_ok else {"error": "单指数 HTML 不内嵌子文档，manifest.embedded 必须为空对象"}))
    embedded: dict[str, Any] = {} if isinstance(emb_raw, dict) else {}

    entries = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), list) else []
    ctx["entries"] = entries
    art_errors = _validate_single_artifact_entries(root, area, code, day, report_rel, entries,
                                                   include_manifest_role=False)
    blobs: dict[str, bytes] = {}
    bad_files: list[str] = []
    for a in entries:
        if not isinstance(a, dict):
            continue
        rel = str(a.get("path") or "")
        p = C.safe_relpath(root, rel)
        if p is None or not p.is_file():
            bad_files.append(f"{rel}:missing_or_unsafe")
            continue
        try:
            data = p.read_bytes()
        except OSError:
            bad_files.append(f"{rel}:unreadable")
            continue
        blobs[rel] = data
        if len(data) != a.get("bytes") or C.sha256_bytes(data) != a.get("sha256"):
            bad_files.append(f"{rel}:hash_mismatch")
    _add_check(checks, "manifest.artifacts", not art_errors and not bad_files,
               **({"errors": (art_errors + bad_files)[:20]} if (art_errors or bad_files) else {}))
    ctx["blobs"] = blobs

    closure_bad: list[str] = []
    try:
        def _to_out(rel: str) -> str:
            return rel[len(prefix):] if rel.startswith(prefix) else rel
        actual = {rel for rel, _ in _iter_bundle_files(out)}
        expected = {_to_out(report_rel)} if report_rel.startswith(prefix) else set()
        expected.update(_to_out(str(a.get("path") or "")) for a in entries if isinstance(a, dict))
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        if extra:
            closure_bad.append("未入清单的额外文件:" + ",".join(extra[:10]))
        if missing:
            closure_bad.append("清单文件缺失:" + ",".join(missing[:10]))
    except Exception as exc:  # noqa: BLE001
        closure_bad.append(f"{type(exc).__name__}: {exc}")
    _add_check(checks, "bundle.closure", not closure_bad,
               **({"bad": closure_bad} if closure_bad else {}))

    changed: list[str] = []
    try:
        if rp is None or not rp.is_file() or C.sha256_file(rp) != (manifest.get("report") or {}).get("sha256"):
            changed.append("report")
        for a in entries:
            if not isinstance(a, dict):
                continue
            p = C.safe_relpath(root, str(a.get("path") or ""))
            if p is None or not p.is_file() or C.sha256_file(p) != a.get("sha256"):
                changed.append(str(a.get("path")))
        if C.sha256_file(mp) != ctx.get("manifest_sha256"):
            changed.append(ctx.get("manifest_rel") or C.MANIFEST_NAME)
    except Exception as exc:  # noqa: BLE001
        changed.append(f"error:{type(exc).__name__}")
    _add_check(checks, "freeze.stable", not changed,
               **({"changed": changed[:10]} if changed else {}))

    try:
        recalculated = C.snapshot_root_sha256(
            manifest.get("report") or {}, embedded, entries if isinstance(entries, list) else [])
        _add_check(checks, "snapshot.root_hash", recalculated == manifest.get("input_snapshot_root_sha256"))
    except Exception as exc:  # noqa: BLE001
        _add_check(checks, "snapshot.root_hash", False, error=f"{type(exc).__name__}: {exc}")

    ver_path = root / "VERSION"
    try:
        ver_ok = (not ver_path.is_file()) or manifest.get("version") == ver_path.read_text(encoding="utf-8").strip()
    except OSError:
        ver_ok = False
    _add_check(checks, "version.match", ver_ok)

    # ---- number_manifest + 声明的单指数证据/冻结输入
    nm_rel = prefix + "number_manifest.json"
    nm_bytes = blobs.get(nm_rel)
    nm: dict[str, Any] = {}
    nm_parse_bad: list[str] = []
    if nm_bytes is None:
        nm_parse_bad.append("number_manifest.json 缺失或未入清单")
    else:
        try:
            obj = json.loads(nm_bytes.decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("不是 JSON 对象")
            nm = obj
        except Exception as exc:  # noqa: BLE001
            nm_parse_bad.append(f"{type(exc).__name__}: {exc}")
    _add_check(checks, "number_manifest.parse", not nm_parse_bad,
               **({"bad": nm_parse_bad} if nm_parse_bad else {}))
    nm_sha = C.sha256_bytes(nm_bytes) if nm_bytes is not None else ""
    ctx["number_manifest"] = nm
    ctx["number_manifest_sha256"] = nm_sha

    file_issues: list[str] = []
    files_list = nm.get("files") if isinstance(nm.get("files"), list) else []
    if not files_list:
        file_issues.append("number_manifest.files 缺失或为空")
    for name in files_list:
        if not _is_plain_name(name):
            file_issues.append(f"files 路径非法：{name!r}")
            continue
        if name == report_name:
            continue
        if (prefix + name) not in blobs:
            file_issues.append(f"声明的附件缺失或未入清单：{name}")
    if report_name and report_name not in files_list:
        file_issues.append("number_manifest.files 未包含最终 HTML")
    _add_check(checks, "number_manifest.files", not file_issues,
               **({"bad": file_issues[:20]} if file_issues else {}))

    ev_name = nm.get("oracle_evidence")
    ev_bad: list[str] = []
    ev_bytes: bytes | None = None
    ev_sha = ""
    if not _is_plain_name(ev_name):
        ev_bad.append("number_manifest.oracle_evidence 缺失或路径非法")
    else:
        ev_bytes = blobs.get(prefix + str(ev_name))
        if ev_bytes is None:
            ev_bad.append("single_oracle_evidence 文件缺失或未入清单")
        else:
            ev_sha = C.sha256_bytes(ev_bytes)
            try:
                ev_obj = json.loads(ev_bytes.decode("utf-8"))
                if not isinstance(ev_obj, dict):
                    raise ValueError("不是 JSON 对象")
                if ev_obj.get("schema") != SCHEMA_SINGLE_ORACLE_EVIDENCE:
                    ev_bad.append("evidence.schema 非 iia-single-oracle-evidence/1")
                if ev_obj.get("area") not in (None, "") and ev_obj.get("area") != area:
                    ev_bad.append("evidence.area 与 manifest 不一致")
                if ev_obj.get("code") not in (None, "") and ev_obj.get("code") != code:
                    ev_bad.append("evidence.code 与 manifest 不一致")
            except Exception as exc:  # noqa: BLE001
                ev_bad.append(f"evidence 不可解析：{type(exc).__name__}")
    _add_check(checks, "single.evidence", not ev_bad,
               **({"bad": ev_bad} if ev_bad else {}))
    ctx["evidence_sha256"] = ev_sha

    # ---- 冻结的 single_audit_report_*.json
    ar_rels = sorted(
        rel for rel in blobs
        if rel.startswith(prefix) and "/" not in rel[len(prefix):]
        and rel[len(prefix):].startswith("single_audit_report_") and rel.endswith(".json"))
    ar_bad: list[str] = []
    ar_objs: dict[str, dict[str, Any]] = {}
    for rel in ar_rels:
        name = rel[len(prefix):]
        try:
            obj = json.loads(blobs[rel].decode("utf-8"))
            if not isinstance(obj, dict):
                raise ValueError("不是 JSON 对象")
        except Exception as exc:  # noqa: BLE001
            ar_bad.append(f"{name}:不可解析:{type(exc).__name__}")
            continue
        issues: list[str] = []
        if obj.get("passed") is not True:
            issues.append("passed 非 True")
        cks = obj.get("checks")
        if not isinstance(cks, list) or not cks or any(
                not isinstance(c, dict) or c.get("ok") is not True for c in cks):
            issues.append("checks 为空或存在未通过项")
        if nm_sha and obj.get("manifest_sha256") != nm_sha:
            issues.append("manifest_sha256 未绑定当前 number_manifest")
        if ev_name not in (None, "") and obj.get("evidence_file") not in (None, str(ev_name)):
            issues.append("evidence_file 不一致")
        if ev_sha and obj.get("evidence_sha256") != ev_sha:
            issues.append("evidence_sha256 未绑定当前证据")
        if obj.get("manifest") not in (None, "number_manifest.json"):
            issues.append("manifest 字段非法")
        if "checker_sha256" in obj and obj.get("checker_sha256") != C.checker_sha256(root):
            issues.append("checker_sha256 与当前审计检查器不一致")
        if issues:
            ar_bad.append(f"{name}:{'；'.join(issues)}")
        else:
            ar_objs[rel] = obj
    if not ar_rels:
        ar_bad.append("缺少 single_audit_report_*.json")
    _add_check(checks, "single.audit_report", bool(ar_rels) and not ar_bad and bool(ar_objs),
               **({"bad": ar_bad[:10]} if ar_bad else {}))

    # ---- manifest 对核心工件的哈希绑定
    bind_bad: list[str] = []
    if manifest.get("number_manifest_sha256") != nm_sha:
        bind_bad.append("number_manifest_sha256 与 manifest 不符")
    if ev_sha:
        if manifest.get("single_oracle_evidence_sha256") != ev_sha:
            bind_bad.append("single_oracle_evidence_sha256 不符")
        if manifest.get("single_oracle_evidence_file") != ev_name:
            bind_bad.append("single_oracle_evidence_file 不符")
    primary_name = str(manifest.get("single_audit_report_file") or "")
    if not _is_plain_name(primary_name) or (prefix + primary_name) not in blobs:
        bind_bad.append("single_audit_report_file 缺失或未入清单")
    else:
        if manifest.get("single_audit_report_sha256") != C.sha256_bytes(blobs[prefix + primary_name]):
            bind_bad.append("single_audit_report_sha256 不符")
        if (prefix + primary_name) not in ar_objs:
            bind_bad.append("single_audit_report_file 不是通过且绑定当前内容的审计报告")
    oi_name = nm.get("oracle_inputs")
    if oi_name not in (None, ""):
        if not _is_plain_name(oi_name):
            bind_bad.append("number_manifest.oracle_inputs 路径非法")
        elif (prefix + str(oi_name)) not in blobs:
            bind_bad.append("冻结输入文件缺失或未入清单")
        else:
            if manifest.get("single_oracle_inputs_file") != oi_name:
                bind_bad.append("single_oracle_inputs_file 与 number_manifest 不一致")
            if manifest.get("single_oracle_inputs_sha256") != C.sha256_bytes(blobs[prefix + str(oi_name)]):
                bind_bad.append("single_oracle_inputs_sha256 不符")
    elif manifest.get("single_oracle_inputs_file"):
        bind_bad.append("manifest 声明了冻结输入但 number_manifest 未声明 oracle_inputs")
    oa_present = (prefix + "single_oracle_audit.json") in blobs
    if oa_present or "single_oracle_audit_sha256" in manifest:
        if not oa_present:
            bind_bad.append("single_oracle_audit.json 未入清单")
        elif manifest.get("single_oracle_audit_sha256") != C.sha256_bytes(blobs[prefix + "single_oracle_audit.json"]):
            bind_bad.append("single_oracle_audit_sha256 不符")
        if nm.get("oracle_audit") not in (None, "", "single_oracle_audit.json"):
            bind_bad.append("number_manifest.oracle_audit 非法")
    for fname, key in (("display_manifest.json", "display_manifest_sha256"),
                       ("birth_certificates.json", "birth_certificates_sha256"),
                       ("p1a_raw_receipts.json", "p1a_raw_receipts_sha256"),
                       ("p1a_raw_archive_manifest.json", "p1a_raw_archive_manifest_sha256")):
        if (prefix + fname) in blobs and manifest.get(key) != C.sha256_bytes(blobs[prefix + fname]):
            bind_bad.append(f"{key} 与 manifest 不符")
    _add_check(checks, "manifest.bindings", not bind_bad,
               **({"bad": bind_bad[:16]} if bind_bad else {}))

    # ---- 在临时目录重放 single_report_audit（不改写任何冻结工件）
    replay_bad: list[str] = []
    replay_checks: list[dict[str, Any]] = []
    primary_ar_obj = ar_objs.get(prefix + primary_name) if primary_name else None
    if nm_bytes is None:
        replay_bad.append("number_manifest 缺失，无法重放单指数 oracle 审计")
    else:
        tmp_dir: pathlib.Path | None = None
        try:
            tmp_dir = pathlib.Path(tempfile.mkdtemp(prefix="iia-single-replay-"))
            (tmp_dir / "number_manifest.json").write_bytes(nm_bytes)
            for key in ("oracle_evidence", "oracle_inputs"):
                v = nm.get(key)
                if _is_plain_name(v) and (prefix + str(v)) in blobs:
                    (tmp_dir / str(v)).write_bytes(blobs[prefix + str(v)])
            ext_path = root / "single_oracle_ext.py"
            if ext_path.is_file():
                shutil.copy2(ext_path, tmp_dir / "single_oracle_ext.py")
            import single_report_audit
            rep = single_report_audit.audit_single(tmp_dir / "number_manifest.json")
            if not isinstance(rep, dict):
                replay_bad.append("single_report_audit 返回非对象")
            else:
                rc = rep.get("checks") if isinstance(rep.get("checks"), list) else []
                replay_checks = rc
                if rep.get("passed") is not True:
                    replay_bad.append("single_report_audit 重放未通过")
                bad_ids = [str(c.get("id")) for c in rc
                           if not isinstance(c, dict) or c.get("ok") is not True]
                if bad_ids:
                    replay_bad.append("重放失败检查:" + ",".join(bad_ids[:8]))
                if not rc:
                    replay_bad.append("重放无检查项")
                if primary_ar_obj is not None and not replay_bad:
                    frozen_pairs = sorted(
                        (str(c.get("id")), bool(c.get("ok")))
                        for c in primary_ar_obj.get("checks") or [] if isinstance(c, dict))
                    replay_pairs = sorted(
                        (str(c.get("id")), bool(c.get("ok")))
                        for c in rc if isinstance(c, dict))
                    if frozen_pairs != replay_pairs:
                        replay_bad.append("重放检查集与冻结 single_audit_report 不一致")
        except Exception as exc:  # noqa: BLE001
            replay_bad.append(f"{type(exc).__name__}: {exc}")
        finally:
            if tmp_dir is not None:
                shutil.rmtree(tmp_dir, ignore_errors=True)
    _add_check(checks, "single.audit_replay", not replay_bad,
               **({"bad": replay_bad[:10]} if replay_bad else {}))
    ctx["oracle_replay_checks"] = replay_checks

    # ---- v466 P0 钩子：独立扩展 oracle 冻结审计 gate（存在即强制；fail-closed）
    oa_rel = prefix + "single_oracle_audit.json"
    oa_bytes = blobs.get(oa_rel)
    declared_oa = nm.get("oracle_audit")
    if oa_bytes is None and declared_oa in (None, "") and not _need_p0:
        _add_check(checks, "single.p0.oracle_audit", True, skipped=True,
                   reason="旧 bundle 无 single_oracle_audit.json；仅走 single_report_audit 旧路径")
        ctx["coverage"]["oracle_audit"] = "absent"
    else:
        oa_bad: list[str] = []
        if _need_p0 and declared_oa != "single_oracle_audit.json":
            oa_bad.append("版本>=466 必须声明 number_manifest.oracle_audit=single_oracle_audit.json")
        if oa_bytes is None:
            oa_bad.append("single_oracle_audit.json 缺失或未入清单")
        elif declared_oa not in (None, "", "single_oracle_audit.json"):
            oa_bad.append("number_manifest.oracle_audit 必须为 single_oracle_audit.json")
        oa: dict[str, Any] = {}
        if oa_bytes is not None:
            try:
                parsed = json.loads(oa_bytes.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("不是 JSON 对象")
                oa = parsed
            except Exception as exc:  # noqa: BLE001
                oa_bad.append(f"不可解析：{type(exc).__name__}")
        if oa:
            if oa.get("schema") != SCHEMA_SINGLE_ORACLE_AUDIT:
                oa_bad.append("schema 非 iia-single-oracle-audit/1")
            if oa.get("passed") is not True:
                oa_bad.append("passed 非 True")
            if "ok" in oa and oa.get("ok") is not True:
                oa_bad.append("ok 非 True")
            ocks = oa.get("checks")
            if not isinstance(ocks, list) or not ocks:
                oa_bad.append("checks 为空或缺失")
            else:
                if any(not isinstance(c, dict) or c.get("ok") is not True for c in ocks):
                    oa_bad.append("存在未通过的独立 oracle 检查")
                if any(not c.get("id") for c in ocks if isinstance(c, dict)):
                    oa_bad.append("存在缺少 id 的独立 oracle 检查")
            if oa.get("manifest_sha256") != nm_sha:
                oa_bad.append("manifest_sha256 未绑定当前 number_manifest")
            if oa.get("manifest") not in (None, "number_manifest.json"):
                oa_bad.append("manifest 字段非法")
            cov = oa.get("coverage") if isinstance(oa.get("coverage"), dict) else {}
            if not _empty_like(oa.get("unsupported")):
                oa_bad.append("unsupported 非空")
            if not _empty_like(cov.get("unsupported")):
                oa_bad.append("coverage.unsupported 非空")
            if not _empty_like(cov.get("uncovered")):
                oa_bad.append("coverage.uncovered 非空")
            req, got = cov.get("required"), cov.get("covered")
            if (isinstance(req, int) and not isinstance(req, bool)
                    and isinstance(got, int) and not isinstance(got, bool) and req != got):
                oa_bad.append("coverage.required != coverage.covered")
            inf, ish = oa.get("inputs_file"), oa.get("inputs_sha256")
            if not _is_plain_name(inf):
                oa_bad.append("inputs_file 缺失或路径非法")
            else:
                ib = blobs.get(prefix + str(inf))
                if ib is None:
                    oa_bad.append("inputs_file 不在受管工件中")
                elif C.sha256_bytes(ib) != ish:
                    oa_bad.append("inputs_sha256 与 inputs_file 实际字节不符")
                if isinstance(nm.get("oracle_inputs"), str) and nm.get("oracle_inputs") != inf:
                    oa_bad.append("inputs_file 与 number_manifest.oracle_inputs 不一致")
            orf, orh = oa.get("oracle_file"), oa.get("oracle_sha256")
            if not _is_plain_name(orf):
                oa_bad.append("oracle_file 缺失或路径非法")
            else:
                op = C.safe_relpath(root, str(orf))
                if op is None or not op.is_file():
                    oa_bad.append(f"oracle_file 不存在：{orf}")
                elif C.sha256_file(op) != orh:
                    oa_bad.append("oracle_sha256 与 oracle_file 实际字节不符")
        _add_check(checks, "single.p0.oracle_audit", not oa_bad,
                   **({"bad": oa_bad[:16]} if oa_bad else {}))
        ctx["coverage"]["oracle_audit"] = {
            "present": True, "passed": oa.get("passed") if oa else None,
            "checks": len(oa.get("checks") or []) if isinstance(oa.get("checks"), list) else 0,
            "inputs_file": oa.get("inputs_file"), "oracle_file": oa.get("oracle_file"),
        }
        ctx["oracle_audit"] = oa

    # ---- 冻结输入（gzip JSON）gate
    oi_name = nm.get("oracle_inputs")
    present_oi = sorted(
        rel for rel in blobs
        if rel.startswith(prefix + "single_oracle_inputs_") and rel.endswith(".json.gz")
        and "/" not in rel[len(prefix):])
    if oi_name in (None, "") and not present_oi and not _need_p0:
        _add_check(checks, "single.frozen_inputs", True, skipped=True,
                   reason="旧 bundle 未提供冻结输入 single_oracle_inputs_*.json.gz")
        ctx["coverage"]["frozen_inputs"] = "absent"
    else:
        fi_bad: list[str] = []
        if not _is_plain_name(oi_name):
            fi_bad.append("number_manifest.oracle_inputs 未声明或路径非法")
        elif (prefix + str(oi_name)) not in blobs:
            fi_bad.append("冻结输入文件缺失或未入清单")
        else:
            try:
                obj = json.loads(gzip.decompress(blobs[prefix + str(oi_name)]).decode("utf-8"))
                if not isinstance(obj, dict):
                    raise ValueError("不是 JSON 对象")
                if obj.get("schema") != SCHEMA_SINGLE_ORACLE_INPUTS:
                    fi_bad.append("schema 非 iia-single-oracle-inputs/1")
                if obj.get("area") not in (None, "") and obj.get("area") != area:
                    fi_bad.append("area 与 manifest 不一致")
                if obj.get("code") not in (None, "") and obj.get("code") != code:
                    fi_bad.append("code 与 manifest 不一致")
            except Exception as exc:  # noqa: BLE001
                fi_bad.append(f"gzip/JSON 不可解析：{type(exc).__name__}")
        for rel in present_oi:
            if _is_plain_name(oi_name) and rel != prefix + str(oi_name):
                fi_bad.append("存在未声明的额外冻结输入：" + rel[len(prefix):])
        _add_check(checks, "single.frozen_inputs", not fi_bad,
                   **({"bad": fi_bad[:12]} if fi_bad else {}))
        ctx["coverage"]["frozen_inputs"] = {"present": True, "file": oi_name}

    # ---- display_manifest / birth_certificates（新版强制；旧版存在即校验绑定）
    dm_rel, bc_rel = prefix + "display_manifest.json", prefix + "birth_certificates.json"
    dm_bytes, bc_bytes = blobs.get(dm_rel), blobs.get(bc_rel)
    if dm_bytes is None and bc_bytes is None and not _need_p0:
        _add_check(checks, "single.display_manifest", True, skipped=True, reason="display_manifest.json 未提供")
        _add_check(checks, "single.birth_certificates", True, skipped=True, reason="birth_certificates.json 未提供")
    else:
        dm: dict[str, Any] = {}
        dm_bad: list[str] = []
        dm_html_match = ""
        if dm_bytes is None:
            dm_bad.append("display_manifest.json 缺失（提供出生证时必须同时提供）")
        else:
            try:
                parsed_dm = json.loads(dm_bytes.decode("utf-8"))
                if not isinstance(parsed_dm, dict):
                    raise ValueError("不是 JSON 对象")
                dm = parsed_dm
                if dm.get("html") not in (None, report_name):
                    dm_bad.append("html 字段不是最终报告")
                # number_display.manifest_for 用文本模式 read_text（Windows 上把
                # CRLF 规范为 LF）后再哈希；因此同时接受原始字节哈希与
                # universal-newline 规范化文本哈希——两者都由同一份实际 HTML
                # 字节确定，原始字节闭包另由 report.hash/seal 强制。
                _raw_hash = C.sha256_bytes(raw)
                _norm_hash = C.sha256_text(
                    raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n"))
                if dm.get("html_sha256") == _raw_hash:
                    dm_html_match = "raw_bytes"
                elif dm.get("html_sha256") == _norm_hash:
                    dm_html_match = "newline_normalized"
                else:
                    dm_bad.append("html_sha256 与最终 HTML 不符")
                amb = dm.get("ambiguous")
                if not isinstance(amb, int) or isinstance(amb, bool) or amb < 0:
                    dm_bad.append("ambiguous 非非负整数")
                cnt = dm.get("count")
                if not isinstance(cnt, int) or isinstance(cnt, bool) or cnt <= 0:
                    dm_bad.append("count 非正整数")
                elif isinstance(dm.get("numbers"), list) and len(dm["numbers"]) != cnt:
                    dm_bad.append("numbers 数量 != count")
                cc = dm.get("cell_count")
                if cc is not None and (not isinstance(cc, int) or isinstance(cc, bool) or cc <= 0):
                    dm_bad.append("cell_count 非正整数")
                if isinstance(amb, int) and not isinstance(amb, bool) and amb != 0:
                    dm_bad.append(f"ambiguous 非零：{amb}")
                # v470 token-level display binding: 用 number_display 的完整绑定比较
                # （feature/html/scan_mode/count/numbers/text_numbers/cells/...，排除 generated_at）。
                if not dm_bad:
                    try:
                        import number_display as _nd
                        _html_text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
                        _re_dm = _nd.manifest_html(_html_text, str(dm.get("feature") or ""),
                                                   str(dm.get("html") or report_name))
                        _bind_diff = _nd.binding_errors(dm, _re_dm)
                        if _bind_diff:
                            dm_bad.append("display 完整绑定不一致：" + ",".join(_bind_diff))
                    except Exception as _dm_exc:  # noqa: BLE001
                        dm_bad.append(f"token级重扫失败：{type(_dm_exc).__name__}: {_dm_exc}")
            except Exception as exc:  # noqa: BLE001
                dm_bad.append(f"不可解析：{type(exc).__name__}")
        _add_check(checks, "single.display_manifest", not dm_bad,
                   **({"bad": dm_bad[:12]} if dm_bad else {}))
        if dm_bytes is not None and not dm_bad:
            ctx["coverage"]["display_manifest"] = {
                "count": dm.get("count"), "ambiguous": dm.get("ambiguous"),
                "html_sha256_match": dm_html_match,
            }
        bc_bad: list[str] = []
        if bc_bytes is None:
            bc_bad.append("birth_certificates.json 缺失（提供 display_manifest 时必须同时提供）")
        else:
            try:
                bc = json.loads(bc_bytes.decode("utf-8"))
                if not isinstance(bc, dict):
                    raise ValueError("不是 JSON 对象")
                if dm_bytes is not None and bc.get("display_sha256") != C.sha256_bytes(dm_bytes):
                    bc_bad.append("display_sha256 与 display_manifest 实际字节不符")
                if bc.get("number_sha256") != nm_sha:
                    bc_bad.append("number_sha256 与 number_manifest 实际字节不符")
                bcnt = bc.get("count")
                certs = bc.get("certs")
                if not isinstance(bcnt, int) or isinstance(bcnt, bool) or bcnt < 0:
                    bc_bad.append("count 非法")
                elif isinstance(certs, list) and len(certs) != bcnt:
                    bc_bad.append("certs 数量 != count")
                if dm and isinstance(dm.get("count"), int) and not isinstance(dm.get("count"), bool) \
                        and bcnt != dm.get("count"):
                    bc_bad.append("count 与 display_manifest.count 不一致")
            except Exception as exc:  # noqa: BLE001
                bc_bad.append(f"不可解析：{type(exc).__name__}")
        _add_check(checks, "single.birth_certificates", not bc_bad,
                   **({"bad": bc_bad[:12]} if bc_bad else {}))

    # ---- P1a raw ledger（新版强制；旧版存在即要求 archive manifest + 完整校验）
    pr_rel = prefix + "p1a_raw_receipts.json"
    am_rel = prefix + "p1a_raw_archive_manifest.json"
    sr_rel = prefix + "source_receipts.json"
    pr_bytes, am_bytes = blobs.get(pr_rel), blobs.get(am_rel)
    if pr_bytes is None and am_bytes is None and not _need_p1a:
        _add_check(checks, "p1a.raw_receipts", True, skipped=True, reason="未提供 p1a_raw_receipts.json")
        _add_check(checks, "p1a.raw_archive_manifest", True, skipped=True, reason="未提供 p1a_raw_archive_manifest.json")
    else:
        pr_bad: list[str] = []
        am_bad: list[str] = []
        pr_obj: Any = None
        am_obj: Any = None
        if pr_bytes is None:
            pr_bad.append("p1a_raw_receipts.json 缺失（存在归档清单）")
        else:
            try:
                pr_obj = json.loads(pr_bytes.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                pr_bad.append(f"p1a_raw_receipts 不可解析：{type(exc).__name__}")
        if am_bytes is None:
            am_bad.append("p1a_raw_archive_manifest.json 缺失")
        else:
            try:
                am_obj = json.loads(am_bytes.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                am_bad.append(f"p1a_raw_archive_manifest 不可解析：{type(exc).__name__}")
        sr_obj: Any = None
        if sr_rel in blobs:
            try:
                sr_obj = json.loads(blobs[sr_rel].decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                pr_bad.append(f"source_receipts 不可解析：{type(exc).__name__}")
        if pr_obj is not None:
            try:
                if _need_p1a:
                    if not isinstance(pr_obj, dict):
                        pr_bad.append("p1a_raw_receipts 顶层不是对象")
                    else:
                        if pr_obj.get("profile") != C.SINGLE_PROFILE:
                            pr_bad.append("p1a_raw_receipts.profile 不是 single")
                        if pr_obj.get("area") != area:
                            pr_bad.append("p1a_raw_receipts.area 与 manifest 不一致")
                        if pr_obj.get("code") != code:
                            pr_bad.append("p1a_raw_receipts.code 与 manifest 不一致")
                        if str(pr_obj.get("day") or "") != day:
                            pr_bad.append("p1a_raw_receipts.day 与 manifest 不一致")
                if isinstance(pr_obj, dict) and pr_obj.get("profile") == C.SINGLE_PROFILE:
                    import single_raw_receipts as _SRR
                    pr_bad.extend(str(x) for x in _SRR.verify_single_ledger(root, pr_obj, sr_obj)[:20])
                else:
                    pr_bad.extend(str(x) for x in PR.verify_ledger(root, pr_obj, sr_obj)[:20])
            except Exception as exc:  # noqa: BLE001
                pr_bad.append(f"verify_ledger 异常：{type(exc).__name__}: {exc}")
        if pr_obj is not None and am_obj is not None:
            try:
                am_bad.extend(str(x) for x in PR.verify_archive_manifest(root, pr_obj, am_obj)[:20])
            except Exception as exc:  # noqa: BLE001
                am_bad.append(f"verify_archive_manifest 异常：{type(exc).__name__}: {exc}")
        _add_check(checks, "p1a.raw_receipts", not pr_bad,
                   **({"bad": pr_bad[:20]} if pr_bad else {}))
        _add_check(checks, "p1a.raw_archive_manifest", not am_bad,
                   **({"bad": am_bad[:20]} if am_bad else {}))
        ctx["coverage"]["p1a_raw"] = {"present": True}

    # ---- v467 官方日历 provenance：新版强制；旧版仅在存在时复核
    cal_bad: list[str] = []
    cal_rel = prefix + "calendar_provenance_report.json"
    cal_bytes = blobs.get(cal_rel)
    if cal_bytes is None and not _need_p1a:
        _add_check(checks, "calendar.provenance", True, skipped=True,
                   reason="旧 bundle 未提供 calendar_provenance_report.json")
        ctx["coverage"]["calendar_provenance"] = "absent"
    else:
        if cal_bytes is None:
            cal_bad.append("calendar_provenance_report.json 缺失或未入清单")
        if _need_p1a and (prefix + "calendar_sources/capture.json") not in blobs:
            cal_bad.append("calendar_sources/capture.json 缺失或未入清单")
        if cal_bytes is not None:
            try:
                import calendar_provenance as _CP
                cv = _CP.verify_calendar_provenance(
                    calendar_path=root / "market_calendar.json",
                    report_path=out / "calendar_provenance_report.json",
                    trace_dir=None,
                    area=area,
                )
                if cv.get("verified") is not True or cv.get("status") != "verified":
                    fails = [str(x) for x in (cv.get("failures") or []) if x]
                    cal_bad.append("verify_calendar_provenance: " + (",".join(fails[:8]) or "unverified"))
            except Exception as exc:  # noqa: BLE001
                cal_bad.append(f"verify_calendar_provenance 异常：{type(exc).__name__}: {exc}")
        _add_check(checks, "calendar.provenance", not cal_bad,
                   **({"bad": cal_bad[:12]} if cal_bad else {}))
        ctx["coverage"]["calendar_provenance"] = {"present": True, "verified": not cal_bad}

    # ---- 落盘签发前：磁盘实际字节仍等于受审快照（TOCTOU 兜底）
    changed_final: list[str] = []
    try:
        rp2 = C.safe_relpath(root, report_rel)
        if rp2 is None or not rp2.is_file() or C.sha256_file(rp2) != (manifest.get("report") or {}).get("sha256"):
            changed_final.append("report")
        for a in entries:
            if not isinstance(a, dict):
                continue
            p2 = C.safe_relpath(root, str(a.get("path") or ""))
            if p2 is None or not p2.is_file() or C.sha256_file(p2) != a.get("sha256"):
                changed_final.append(str(a.get("path")))
        if C.sha256_file(mp) != ctx.get("manifest_sha256"):
            changed_final.append(ctx.get("manifest_rel") or C.MANIFEST_NAME)
    except Exception as exc:  # noqa: BLE001
        changed_final.append(f"error:{type(exc).__name__}")
    _add_check(checks, "freeze.stable_final", not changed_final,
               **({"changed": changed_final[:10]} if changed_final else {}))
    ctx["coverage"].update({
        "oracle_replay": {"replayed": bool(replay_checks), "checks": len(replay_checks),
                          "passed": not replay_bad},
        "oracle_report_checks": len(replay_checks),
        "number_manifest_sha256": nm_sha,
        "single_oracle_evidence_sha256": ev_sha,
    })
    return checks, ctx


def single_audit(root: pathlib.Path, out_dir: pathlib.Path) -> dict[str, Any]:
    """单指数交付唯一签发者：全部检查通过才写 audit_report/seal/初始 delivery_state。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    checks, ctx = run_single_checks(root, out)
    passed = bool(checks) and all(bool(c.get("ok")) for c in checks)
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    manifest = ctx.get("manifest") if isinstance(ctx.get("manifest"), dict) else {}
    checker = C.single_checker_sha256(root)
    plan = C.plan_sha256(root)
    inputs: dict[str, Any] = {
        "manifest_path": ctx.get("manifest_rel"),
        "manifest_sha256": ctx.get("manifest_sha256"),
        "report_sha256": (manifest.get("report") or {}).get("sha256"),
        "artifact_count": len(manifest.get("artifacts") or []),
        "input_snapshot_root_sha256": manifest.get("input_snapshot_root_sha256"),
        "version": manifest.get("version"),
        "build_id": manifest.get("build_id"),
        "generation_id": manifest.get("generation_id"),
        "report_key": manifest.get("report_key"),
        "profile": C.SINGLE_PROFILE,
        "number_manifest_sha256": ctx.get("number_manifest_sha256", ""),
        "evidence_sha256": ctx.get("evidence_sha256", ""),
    }
    report: dict[str, Any] = {
        "schema": C.SCHEMA_AUDIT,
        "auditor": SINGLE_AUDITOR_ID,
        "audit_version": SINGLE_AUDIT_VERSION,
        "profile": C.SINGLE_PROFILE,
        "generated_at": now,
        "checker_sha256": checker,
        "plan_sha256": plan,
        "inputs": inputs,
        "counts": None,
        "checks": checks,
        "coverage": ctx.get("coverage"),
        "passed": passed,
        "seal_issued": False,
        "limitation": "单指数交付 profile 独立只读审计签发（本地/离线）；是否已锚定由本地账本/外部锚回执与当前状态决定。",
    }
    if not passed:
        report["schema"] = C.SCHEMA_AUDIT_FAILURE
        report["failed_checks"] = [c.get("id") for c in checks if not c.get("ok")]
        _write_single_failure(out, report)
        return report
    audit_bytes = C.canonical_bytes(report)
    ap = out / C.AUDIT_NAME
    if ap.exists():
        C.set_readonly(ap, False)
    ap.write_bytes(audit_bytes)
    C.set_readonly(ap, True)
    audit_sha = C.sha256_bytes(audit_bytes)
    artifacts = list(manifest.get("artifacts") or [])
    artifacts.append({
        "role": C.SINGLE_MANIFEST_ROLE,
        "path": ctx.get("manifest_rel"),
        "bytes": len(ctx.get("manifest_bytes") or b""),
        "sha256": ctx.get("manifest_sha256"),
    })
    artifacts.sort(key=lambda a: str(a.get("role")))
    seal: dict[str, Any] = {
        "schema": C.SCHEMA_SEAL,
        "status": "complete",
        "hash_alg": "sha256",
        "issuer": {"audit_version": SINGLE_AUDIT_VERSION, "auditor": SINGLE_AUDITOR_ID,
                   "audit_report_sha256": audit_sha},
        "issued_at": now,
        "profile": C.SINGLE_PROFILE,
        "area": manifest.get("area"),
        "code": manifest.get("code"),
        "build_id": manifest.get("build_id") or "",
        "version": manifest.get("version") or "",
        "report_date": manifest.get("report_date") or ctx.get("day"),
        "data_cutoff": manifest.get("data_cutoff"),
        "targets": manifest.get("targets") or {},
        "params_hash": manifest.get("params_hash") or "",
        "generation_id": manifest.get("generation_id") or "",
        "report_key": manifest.get("report_key") or ctx.get("report_key") or "",
        "input_snapshot_root_sha256": manifest.get("input_snapshot_root_sha256"),
        "plan_sha256": plan,
        "checker_sha256": checker,
        "bundle_root": ".",
        "artifacts": artifacts,
        "report": manifest.get("report"),
        "embedded": manifest.get("embedded") or {},
        "counts": manifest.get("counts"),
        "audit_report_sha256": audit_sha,
        "audit_passed": True,
        "supersedes_seal_sha256": manifest.get("supersedes_seal_sha256"),
        "created_at": manifest.get("created_at"),
        "manifest_sha256": ctx.get("manifest_sha256"),
        "note": "单指数交付 profile 由 single_audit 独立签发；锚定状态不由 seal 自证，由本地账本/外部锚当前记录判定。",
    }
    sp = out / C.SEAL_NAME
    tmp = out / (C.SEAL_NAME + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_bytes(C.canonical_bytes(seal))
    if sp.exists():
        C.set_readonly(sp, False)
    os.replace(tmp, sp)
    C.set_readonly(sp, True)
    seal_sha = C.sha256_bytes(sp.read_bytes())
    # 初始交付状态：本地已封存但尚未登记锚账本（anchor_generation 会原子覆盖为真实状态）。
    ds = {
        "schema": C.SCHEMA_DELIVERY_STATE,
        "report_key": seal["report_key"],
        "generation_id": seal["generation_id"],
        "seal_sha256": seal_sha,
        "anchor_level": "none",
        "anchor_state": "unanchored",
        "anchored": False,
        "external_trusted": False,
        "delivery_state": "sealed_unanchored",
        "limitation": "尚未登记锚账本；仅本地 seal 自洽，未被外部可信锚锚定。",
        "recorded_at": now,
    }
    _write_json_atomic(out / C.DELIVERY_STATE_NAME, ds, readonly=True)
    failp = out / C.AUDIT_FAILURE_NAME
    if failp.exists():
        C.set_readonly(failp, False)
        try:
            failp.unlink()
        except OSError:
            pass
    report["seal_issued"] = True
    report["seal_sha256"] = seal_sha
    report["delivery_state"] = "sealed_unanchored"
    report["anchor_state"] = "unanchored"
    return report


# ---------------------------------------------------------------------------
# 只读快照 / 原子发布 / 收尾
# ---------------------------------------------------------------------------

class _SingleGenerationGuard(report_delivery.GenerationGuard):
    """在 atlas 的逐文件备份之外再整目录备份，abort 可清掉新代新增的任意文件。

    report_delivery.GenerationGuard.abort 只还原旧 manifest 列出的文件，不会删除
    新代新增的非协议文件；那会让旧包因 bundle.closure 失败。本类在 begin 前
    原样复制整个 live 目录，abort 时整目录换回；成功 commit 才清理两份备份。
    """

    def __init__(self, root: pathlib.Path, out_dir: pathlib.Path):
        super().__init__(root, out_dir)
        self._single_backup: pathlib.Path | None = None
        self._single_had_live = False
        self._single_active = False
        self._single_done = False

    def begin(self) -> "_SingleGenerationGuard":
        if self.out.exists():
            backup = pathlib.Path(tempfile.mkdtemp(
                prefix=f"iia-single-rollback-{self.out.name}-"))
            try:
                shutil.copytree(self.out, backup / "live", symlinks=True)
            except Exception:
                report_delivery._remove_tree_force(backup)
                raise
            self._single_backup = backup
            self._single_had_live = True
        self._single_active = True
        try:
            super().begin()
        except Exception:
            self._restore_single_dir()
            self._single_done = True
            raise
        return self

    def _restore_single_dir(self) -> None:
        if not self._single_active:
            return
        try:
            report_delivery._remove_tree_force(self.out)
            if (self._single_had_live and self._single_backup is not None
                    and (self._single_backup / "live").is_dir()):
                shutil.copytree(self._single_backup / "live", self.out, symlinks=True)
        finally:
            if self._single_backup is not None:
                report_delivery._remove_tree_force(self._single_backup)
                self._single_backup = None
            self._single_active = False

    def abort(self) -> None:
        if self._single_done:
            return
        try:
            super().abort()
        finally:
            self._restore_single_dir()
            self._single_done = True

    def commit(self) -> None:
        if self._single_done:
            return
        try:
            super().commit()
        finally:
            if self._single_backup is not None:
                report_delivery._remove_tree_force(self._single_backup)
                self._single_backup = None
            self._single_active = False
            self._single_done = True


def begin_single_build(root: pathlib.Path, out_dir: pathlib.Path) -> "report_delivery.GenerationGuard":
    """为单指数交付开启整目录暂存/回滚上下文（复用 GenerationGuard 协议）。"""
    return _SingleGenerationGuard(root, out_dir).begin()


def abort_single_build(guard: Any) -> None:
    """幂等 abort（finalize 异常与 run finally 可各调用一次）。"""
    if guard is None or getattr(guard, "_single_build_aborted", False):
        return
    guard.abort()
    try:
        setattr(guard, "_single_build_aborted", True)
    except Exception:  # noqa: BLE001
        pass


def commit_single_build(guard: Any) -> None:
    """幂等 commit：清理 guard 备份，仅新代完整签发/锚定成功后调用。"""
    if guard is None or getattr(guard, "_single_build_committed", False):
        return
    guard.commit()
    try:
        setattr(guard, "_single_build_committed", True)
    except Exception:  # noqa: BLE001
        pass


def _copy_referenced_trace(root: pathlib.Path, out: pathlib.Path, base: pathlib.Path) -> None:
    """把 P1a raw ledger 引用的 trace 归档一并复制进只读快照（审计需读 raw 字节）。"""
    pr_path = out / "p1a_raw_receipts.json"
    if not pr_path.is_file():
        return
    try:
        obj = json.loads(pr_path.read_text(encoding="utf-8"))
        archive_rel = str(obj.get("archive_rel") or "")
    except Exception:  # noqa: BLE001
        return
    if not archive_rel:
        return
    src = C.safe_relpath(root, archive_rel)
    if src is None or not src.is_dir() or C.is_link_like(src):
        return
    try:
        for p in src.rglob("*"):
            if C.is_link_like(p):
                return
    except OSError:
        return
    dst = base.joinpath(*pathlib.PurePosixPath(archive_rel).parts)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst)


def _snapshot_ignore_patterns() -> list[str]:
    return sorted(set(report_delivery.SNAPSHOT_EXCLUDE) | {"*.tmp", ".snapshot-*"})


def freeze_single_generation(root: pathlib.Path, out_dir: pathlib.Path,
                             manifest: dict[str, Any], area: str, code: str, day: str) -> pathlib.Path:
    """把单指数交付目录复制为独立只读快照（同卷，原子发布前置；不触碰 live）。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    area, code, day = _validate_coords(area, code, day)
    if manifest.get("report_key") != _report_key(area, code, day):
        raise RuntimeError("manifest.report_key 与单指数坐标不一致，拒绝冻结")
    gen = str(manifest.get("generation_id") or "")
    if not gen:
        raise RuntimeError("generation_manifest 缺少 generation_id，拒绝冻结")
    base = report_delivery.generations_root(root) / f"{gen}-{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=False)
    try:
        rel_day = pathlib.Path(C.SINGLE_REPORTS_DIR) / area / code / day
        src_day = root / rel_day
        dst_day = base / rel_day
        dst_day.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_day, dst_day,
                        ignore=shutil.ignore_patterns(*_snapshot_ignore_patterns()))
        for name in ("VERSION", "market_calendar.json", "market_calendar_hk.json", C.PLAN_RELPATH,
                     C.LEGACY_PLAN_RELPATH,
                     *C.CHECKER_FILES, *C.SINGLE_CHECKER_FILES):
            src = root / name
            if src.is_file():
                dst = base / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists():
                    shutil.copy2(src, dst)
        for src in root.glob("*.py"):
            dst = base / src.name
            if not dst.exists():
                shutil.copy2(src, dst)
        _copy_referenced_trace(root, out, base)
        # 清单中的所有工件/报告必须在快照中逐字节一致。
        for a in manifest.get("artifacts") or []:
            rel = str(a.get("path") or "")
            p = C.safe_relpath(base, rel)
            if p is None or not p.is_file():
                raise RuntimeError(f"冻结快照缺少工件：{rel}")
            data = p.read_bytes()
            if len(data) != a.get("bytes") or C.sha256_bytes(data) != a.get("sha256"):
                raise RuntimeError(f"冻结快照工件哈希不符：{rel}")
        rp = C.safe_relpath(base, str((manifest.get("report") or {}).get("path") or ""))
        if rp is None or not rp.is_file():
            raise RuntimeError("冻结快照缺少最终报告")
        rb = rp.read_bytes()
        if (len(rb) != (manifest.get("report") or {}).get("bytes")
                or C.sha256_bytes(rb) != (manifest.get("report") or {}).get("sha256")):
            raise RuntimeError("冻结快照最终报告哈希不符")
        mp = dst_day / C.MANIFEST_NAME
        if not mp.is_file() or C.is_link_like(mp):
            raise RuntimeError("冻结快照缺少 generation_manifest.json")
        report_delivery._make_readonly_tree(base)
        return base
    except Exception:
        report_delivery._remove_tree_force(base)
        raise


def publish_single_snapshot(root: pathlib.Path, out_dir: pathlib.Path,
                            snapshot_root: pathlib.Path, area: str, code: str,
                            day: str) -> dict[str, Any]:
    """把已签发的只读快照目录原子换入 live；失败则把旧目录换回。"""
    root, out, snapshot_root = (pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve(),
                                pathlib.Path(snapshot_root).resolve())
    area, code, day = _validate_coords(area, code, day)
    rel = pathlib.Path(C.SINGLE_REPORTS_DIR) / area / code / day
    live = root / rel
    snap = snapshot_root / rel
    retired = snapshot_root / "_retired"
    if not snap.is_dir():
        raise RuntimeError("快照缺少单指数交付目录，拒绝发布")
    moved_old: list[tuple[pathlib.Path, pathlib.Path]] = []
    moved_new: list[tuple[pathlib.Path, pathlib.Path]] = []
    try:
        if live.exists():
            old = retired / rel
            old.parent.mkdir(parents=True, exist_ok=True)
            os.replace(live, old)
            moved_old.append((live, old))
        live.parent.mkdir(parents=True, exist_ok=True)
        os.replace(snap, live)
        moved_new.append((live, snap))
        return {"mode": "readonly-generation-copy+atomic-dir-swap",
                "swapped": [live.relative_to(root).as_posix()],
                "snapshot": str(snapshot_root)}
    except Exception:
        for lv, sp in reversed(moved_new):
            try:
                os.replace(lv, sp)
            except OSError:
                pass
        for lv, old in reversed(moved_old):
            try:
                os.replace(old, lv)
            except OSError:
                pass
        raise


def _quarantine_single_live(root: pathlib.Path, snapshot_root: pathlib.Path,
                            area: str, code: str, day: str) -> None:
    """锚失败且存在旧代时：把刚发布的新 live 移出，由 guard.abort 恢复旧文件集。"""
    live = root / C.SINGLE_REPORTS_DIR / area / code / day
    if live.exists():
        dst = snapshot_root / "_rolled_back" / C.SINGLE_REPORTS_DIR / area / code / day
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(live, dst)


def _restore_old_manifest_if_needed(guard: Any, old_manifest_bytes: bytes | None,
                                    mp: pathlib.Path) -> None:
    if guard is None and old_manifest_bytes is not None:
        C.set_readonly(mp, False)
        mp.write_bytes(old_manifest_bytes)
        C.set_readonly(mp, True)


def _validate_issued_single_snapshot(snap_root: pathlib.Path, snap_out: pathlib.Path,
                                     manifest: Mapping[str, Any], audit: Any,
                                     *, returncode: int) -> list[str]:
    """发布前校验独立子进程真的完成了 seal，而不只是留下 passed 报告。"""
    issues: list[str] = []
    if returncode != 0:
        issues.append(f"审计子进程 returncode={returncode}")
    if not isinstance(audit, dict):
        return issues + ["审计结果不是对象"]
    if audit.get("passed") is not True:
        issues.append("audit.passed 非 True")
    if audit.get("seal_issued") is not True:
        issues.append("audit.seal_issued 非 True")
    ap = snap_out / C.AUDIT_NAME
    audit_obj: dict[str, Any] = {}
    if not ap.is_file():
        issues.append("audit_report.json 不存在")
    else:
        try:
            parsed = json.loads(ap.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                audit_obj = parsed
            else:
                issues.append("audit_report.json 非对象")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"audit_report.json 不可解析：{type(exc).__name__}")
    if audit_obj:
        if audit_obj.get("passed") is not True:
            issues.append("audit_report.passed 非 True")
        if audit_obj.get("auditor") != SINGLE_AUDITOR_ID:
            issues.append("audit_report.auditor 非单指数签发者")
        if audit_obj.get("profile") != C.SINGLE_PROFILE:
            issues.append("audit_report.profile 非 single")
        ac = audit_obj.get("checks")
        if not isinstance(ac, list) or not ac or any(
                not isinstance(c, dict) or c.get("ok") is not True for c in ac):
            issues.append("audit_report.checks 为空或含失败项")
    sp = snap_out / C.SEAL_NAME
    seal_obj: dict[str, Any] = {}
    seal_bytes = b""
    if not sp.is_file():
        issues.append("封存快照缺少 seal.json")
    else:
        try:
            seal_bytes = sp.read_bytes()
            parsed = json.loads(seal_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                seal_obj = parsed
            else:
                issues.append("seal.json 非对象")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"seal.json 不可解析：{type(exc).__name__}")
    if seal_obj:
        if seal_obj.get("schema") != C.SCHEMA_SEAL:
            issues.append("seal.schema 非法")
        if seal_obj.get("status") != "complete" or seal_obj.get("audit_passed") is not True:
            issues.append("seal.status/audit_passed 非法")
        if seal_obj.get("hash_alg") != "sha256" or seal_obj.get("profile") != C.SINGLE_PROFILE:
            issues.append("seal.hash_alg/profile 非法")
        if seal_obj.get("bundle_root") != ".":
            issues.append("seal.bundle_root 非 .")
        for key in ("report_key", "area", "code", "report_date", "generation_id", "build_id"):
            if seal_obj.get(key) != manifest.get(key):
                issues.append(f"seal.{key} 与 manifest 不一致")
        if seal_obj.get("report") != manifest.get("report"):
            issues.append("seal.report 与 manifest 不一致")
        if ap.is_file() and seal_obj.get("audit_report_sha256") != C.sha256_file(ap):
            issues.append("seal.audit_report_sha256 与 audit_report 不符")
        mp_snap = snap_out / C.MANIFEST_NAME
        if not mp_snap.is_file() or seal_obj.get("manifest_sha256") != C.sha256_file(mp_snap):
            issues.append("seal.manifest_sha256 与 generation_manifest 不符")
        if seal_obj.get("checker_sha256") != C.single_checker_sha256(snap_root):
            issues.append("seal.checker_sha256 与快照 checker 不符")
        if seal_obj.get("plan_sha256") != C.plan_sha256(snap_root, version=seal_obj.get("version")):
            issues.append("seal.plan_sha256 与快照 plan 不符")
        if seal_obj.get("audit_report_sha256") is None or seal_obj.get("manifest_sha256") is None:
            issues.append("seal 缺少审计/清单绑定")
        # delivery_state 初始态也必须绑定同一 seal / generation。
        try:
            ds_obj = json.loads((snap_out / C.DELIVERY_STATE_NAME).read_text(encoding="utf-8"))
            if (not isinstance(ds_obj, dict)
                    or ds_obj.get("seal_sha256") != C.sha256_bytes(seal_bytes)
                    or ds_obj.get("generation_id") != seal_obj.get("generation_id")
                    or ds_obj.get("report_key") != seal_obj.get("report_key")):
                issues.append("初始 delivery_state 与 seal 不匹配")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"初始 delivery_state 不可读：{type(exc).__name__}")
    return issues


def finalize_single_report(root: pathlib.Path, out_dir: pathlib.Path,
                           area: str, code: str, day: str, *,
                           guard: "report_delivery.GenerationGuard | None" = None) -> dict[str, Any]:
    """生产器收尾：冻结清单 → 只读快照 → 独立签发 → 原子发布 → 锚定。

    审计/签发失败返回 ``passed=False`` 且不发布；锚失败且存在旧代时把新 live
    移出并返回 ``rolled_back=True``（调用方 ``guard.abort()`` 恢复旧代）。本函数
    不主动 commit/abort guard，便于调用方按结果控制回滚边界。
    """
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    area, code, day = _validate_coords(area, code, day)
    mp = out / C.MANIFEST_NAME
    old_manifest_bytes = (mp.read_bytes()
                          if mp.is_file() and not C.is_link_like(mp) else None)
    snap_root: pathlib.Path | None = None
    try:
        try:
            manifest = build_single_manifest(root, out, area, code, day, guard=guard)
        except Exception:
            _restore_old_manifest_if_needed(guard, old_manifest_bytes, mp)
            raise
        try:
            snap_root = freeze_single_generation(root, out, manifest, area, code, day)
        except Exception:
            _restore_old_manifest_if_needed(guard, old_manifest_bytes, mp)
            raise
        snap_out = snap_root / C.SINGLE_REPORTS_DIR / area / code / day
        # 生产不得用 IIA_AUDIT_INPROCESS 绕过独立子进程；测试需额外显式允许开关。
        _allow_test_inprocess = (
            os.environ.get(TEST_INPROCESS_ENV, "").strip() == "1"
            and os.environ.get("IIA_AUDIT_INPROCESS", "").strip() == "1"
        )
        _returncode = 0
        if _allow_test_inprocess:
            audit = single_audit(snap_root, snap_out)
        else:
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-B", str(snap_root / "single_delivery.py"),
                 str(snap_root), str(snap_out), "--issue"],
                cwd=str(snap_root), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=600)
            _returncode = int(proc.returncode)
            audit = {}
            for fname in (C.AUDIT_NAME, C.AUDIT_FAILURE_NAME):
                ap = snap_out / fname
                if ap.is_file():
                    try:
                        audit = json.loads(ap.read_text(encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        audit = {}
                    break
            if not isinstance(audit, dict) or "passed" not in audit:
                audit = {"passed": False, "checks": [],
                         "error": f"independent single auditor subprocess failed rc={proc.returncode}: "
                                  f"{(proc.stderr or proc.stdout)[-500:]}"}
            audit["seal_issued"] = bool((snap_out / C.SEAL_NAME).is_file())
        issued_issues = _validate_issued_single_snapshot(
            snap_root, snap_out, manifest, audit, returncode=_returncode)
        result: dict[str, Any] = {
            "passed": bool(isinstance(audit, dict) and audit.get("passed") is True
                           and not issued_issues),
            "audit": audit if isinstance(audit, dict) else {},
            "manifest": manifest,
            "delivery_state": "invalid",
            "snapshot": {"mode": "readonly-generation-copy", "frozen": True,
                         "generation_id": manifest.get("generation_id"),
                         "report_key": manifest.get("report_key")},
        }
        if issued_issues:
            result["audit"]["passed"] = False
            result["audit"]["seal_issued"] = False
            result["audit"]["error"] = "；".join(issued_issues[:8])
            result["audit"].setdefault("checks", []).append({
                "id": "single.delivery.issued", "ok": False,
                "issues": issued_issues[:12]})
        if not result["passed"]:
            _restore_old_manifest_if_needed(guard, old_manifest_bytes, mp)
            return result
        result["publication"] = publish_single_snapshot(root, out, snap_root, area, code, day)
        anchor_ok = False
        try:
            import anchor_manager
            anch = anchor_manager.anchor_generation(root, out, guard=guard)
            result["anchor"] = anch
            result["delivery_state"] = anch.get("delivery_state", "sealed_unanchored")
            # 本地账本登记成功（ok=True）即已如实完成 unanchored 状态；
            # 只有锚流程报错才视为锚失败并触发旧代回滚。
            anchor_ok = bool(isinstance(anch, dict) and anch.get("ok") is True)
        except Exception as exc:  # noqa: BLE001
            result["anchor"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result["delivery_state"] = "sealed_unanchored"
        if not anchor_ok and guard is not None and getattr(guard, "backup_dir", None) is not None:
            _quarantine_single_live(root, snap_root, area, code, day)
            result["rolled_back"] = True
            result["delivery_state"] = "rolled_back_old_current"
            guard.building = True
            return result
        bp = out / C.BUILDING_NAME
        if bp.exists():
            C.set_readonly(bp, False)
            try:
                bp.unlink()
            except OSError:
                pass
        if guard is not None:
            guard.building = False
        return result
    except Exception:
        # 任何异常都不把旧代留在半失效状态；与 run.py finally 的幂等 abort 配合。
        try:
            abort_single_build(guard)
        except Exception:  # noqa: BLE001
            pass
        if guard is None:
            _restore_old_manifest_if_needed(guard, old_manifest_bytes, mp)
        raise
    finally:
        if snap_root is not None and snap_root.exists():
            report_delivery._remove_tree_force(snap_root)


# ---------------------------------------------------------------------------
# 单 profile 专用 verify
# ---------------------------------------------------------------------------

def verify_single_report(root: pathlib.Path, out_dir: pathlib.Path) -> dict[str, Any]:
    """只读验证单指数交付：hash 闭包 + 独立重放 + 当前锚状态 + 交付状态一致性。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    base: dict[str, Any] = {
        "ok": False, "integrity_ok": False, "passed": False, "profile": C.SINGLE_PROFILE,
        "delivery_state": "invalid", "anchor_state": "unavailable", "anchored": False,
        "legacy": False, "errors": [], "checks": [], "version_drift_only": False,
        "content_integrity_ok": False,
    }
    coords = _coords_from_out(root, out)
    if coords is None:
        base["errors"] = ["out_dir 不在受管单指数路径 reports_single/<area>/<code>/<day>/"]
        return base
    area, code, day = coords
    rk = _report_key(area, code, day)
    prefix = f"{C.SINGLE_REPORTS_DIR}/{area}/{code}/{day}/"
    base.update({"area": area, "code": code, "report_date": day, "report_key": rk})
    seal_path = out / C.SEAL_NAME
    if not seal_path.is_file():
        base["errors"] = ["缺少 seal.json"]
        return base
    try:
        seal_bytes = seal_path.read_bytes()
        seal = json.loads(seal_bytes.decode("utf-8"))
        if not isinstance(seal, dict):
            raise ValueError("不是 JSON 对象")
    except Exception as exc:  # noqa: BLE001
        base["errors"] = [f"seal 解析失败：{type(exc).__name__}"]
        return base

    errors: list[str] = []
    replay_checks: list[dict[str, Any]] = []
    if seal.get("schema") != C.SCHEMA_SEAL:
        errors.append("seal schema 不是当前接受的 v3")
    if seal.get("profile") != C.SINGLE_PROFILE:
        errors.append("seal.profile 不是 single")
    if (seal.get("status") != "complete" or seal.get("audit_passed") is not True
            or seal.get("hash_alg") != "sha256"):
        errors.append("seal status/audit/hash_alg 不合法")
    if seal.get("bundle_root") != ".":
        errors.append("bundle_root 必须为仓库根 .")
    if seal.get("report_key") != rk:
        errors.append("seal.report_key 与受管路径不一致")
    if seal.get("area") != area or seal.get("code") != code or seal.get("report_date") != day:
        errors.append("seal area/code/report_date 与受管路径不一致")
    if seal.get("checker_sha256") != C.single_checker_sha256(root):
        errors.append("checker_sha256 与当前接受单指数审计检查器不一致")
    if seal.get("plan_sha256") != C.plan_sha256(root, version=seal.get("version")):
        errors.append("plan_sha256 与冻结统一规划不一致")
    if not isinstance(seal.get("build_id"), str) or not seal.get("build_id"):
        errors.append("seal.build_id 缺失")
    if seal.get("counts") is not None:
        errors.append("单指数 seal.counts 应为 null")

    entries = seal.get("artifacts") if isinstance(seal.get("artifacts"), list) else []
    rep = seal.get("report") if isinstance(seal.get("report"), dict) else {}
    report_rel = str(rep.get("path") or "")
    art_errors = _validate_single_artifact_entries(root, area, code, day, report_rel, entries,
                                                   include_manifest_role=True)
    if art_errors:
        errors.extend(art_errors[:20])
    roles: dict[str, dict[str, Any]] = {}
    blobs: dict[str, bytes] = {}
    bad_files: list[str] = []
    for a in entries:
        if not isinstance(a, dict):
            continue
        role = str(a.get("role"))
        roles[role] = a
        p = C.safe_relpath(root, str(a.get("path") or ""))
        if p is None or not p.is_file():
            bad_files.append(f"{a.get('path')}:missing_or_unsafe")
            continue
        try:
            data = p.read_bytes()
        except OSError:
            bad_files.append(f"{a.get('path')}:unreadable")
            continue
        blobs[str(a.get("path"))] = data
        if len(data) != a.get("bytes") or C.sha256_bytes(data) != a.get("sha256"):
            bad_files.append(f"{a.get('path')}:hash_mismatch")
    if bad_files:
        errors.extend(bad_files[:10])

    rp = C.safe_relpath(root, report_rel)
    if rp is None or not rp.is_file():
        errors.append("最终报告缺失/路径非法/链接")
    else:
        try:
            raw = rp.read_bytes()
            if len(raw) != rep.get("bytes") or C.sha256_bytes(raw) != rep.get("sha256"):
                errors.append("最终报告哈希不符")
        except OSError:
            errors.append("最终报告不可读")
        if (not report_rel.startswith(prefix) or not report_rel[len(prefix):]
                or "/" in report_rel[len(prefix):]):
            errors.append("最终报告不在受管交付目录顶层")
    if (seal.get("embedded") or {}) != {}:
        errors.append("单指数 seal.embedded 必须为空对象")

    man_a = roles.get(C.SINGLE_MANIFEST_ROLE)
    manifest: dict[str, Any] = {}
    if man_a is None:
        errors.append("seal 缺少 single/generation_manifest 角色")
    else:
        mp = C.safe_relpath(root, str(man_a.get("path") or ""))
        try:
            man_bytes = mp.read_bytes() if mp is not None and mp.is_file() else b""
            if C.sha256_bytes(man_bytes) != man_a.get("sha256"):
                errors.append("generation_manifest 哈希不符")
            manifest = json.loads(man_bytes.decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("不是 JSON 对象")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"generation_manifest 不可读：{type(exc).__name__}")
            manifest = {}
    if manifest:
        if manifest.get("schema") != C.SCHEMA_MANIFEST:
            errors.append("generation_manifest schema 非法")
        if manifest.get("profile") != C.SINGLE_PROFILE:
            errors.append("generation_manifest.profile 不是 single")
        for key in ("generation_id", "report_key", "build_id", "version", "report_date",
                    "input_snapshot_root_sha256", "area", "code"):
            if manifest.get(key) != seal.get(key):
                errors.append(f"manifest 与 seal 的 {key} 不一致")
        if (manifest.get("report") or {}) != (seal.get("report") or {}):
            errors.append("manifest.report 与 seal 不一致")
        if (manifest.get("embedded") or {}) != (seal.get("embedded") or {}):
            errors.append("manifest.embedded 与 seal 不一致")
        if (manifest.get("counts") or {}) != (seal.get("counts") or {}):
            errors.append("manifest.counts 与 seal 不一致")
        m_arts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), list) else []
        expected_roles = {str(a.get("role")) for a in m_arts if isinstance(a, dict)} | {C.SINGLE_MANIFEST_ROLE}
        if set(roles) != expected_roles:
            errors.append("seal artifacts 角色集合与 manifest 闭包不一致")
        for a in m_arts:
            if not isinstance(a, dict):
                continue
            r = str(a.get("role"))
            if roles.get(r) != a:
                errors.append(f"seal artifacts 与 manifest 条目不一致：{r}")
        try:
            recalculated = C.snapshot_root_sha256(rep, seal.get("embedded") or {}, m_arts)
            if recalculated != manifest.get("input_snapshot_root_sha256"):
                errors.append("input_snapshot_root_sha256 复算不一致")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"snapshot root 复算失败：{type(exc).__name__}")

    ap = out / C.AUDIT_NAME
    ar: dict[str, Any] = {}
    if not ap.is_file():
        errors.append("缺少 audit_report.json")
    else:
        try:
            ab = ap.read_bytes()
            if C.sha256_bytes(ab) != seal.get("audit_report_sha256"):
                errors.append("audit_report 哈希与 seal 不符")
            ar = json.loads(ab.decode("utf-8"))
            if not isinstance(ar, dict):
                raise ValueError("不是 JSON 对象")
            if ar.get("schema") != C.SCHEMA_AUDIT or ar.get("auditor") != SINGLE_AUDITOR_ID:
                errors.append("audit_report schema/auditor 非法")
            if ar.get("audit_version") != SINGLE_AUDIT_VERSION:
                errors.append("audit_report.audit_version 非法")
            if ar.get("profile") != C.SINGLE_PROFILE:
                errors.append("audit_report.profile 非法")
            ar_checks = ar.get("checks")
            if (ar.get("passed") is not True or not isinstance(ar_checks, list)
                    or not ar_checks
                    or any(not isinstance(c, dict) or c.get("ok") is not True for c in ar_checks)):
                errors.append("audit_report 不是全部通过")
            if (ar.get("checker_sha256") != seal.get("checker_sha256")
                    or ar.get("plan_sha256") != seal.get("plan_sha256")):
                errors.append("audit_report checker/plan 与 seal 不一致")
            inp = ar.get("inputs") or {}
            for k, v in (("generation_id", seal.get("generation_id")),
                         ("build_id", seal.get("build_id")),
                         ("report_key", seal.get("report_key")),
                         ("report_sha256", (seal.get("report") or {}).get("sha256"))):
                if inp.get(k) != v:
                    errors.append(f"audit_report inputs.{k} 与 seal 不一致")
            if man_a is not None and inp.get("manifest_sha256") != man_a.get("sha256"):
                errors.append("audit_report 未绑定当前 generation_manifest")
            if (man_a is not None and seal.get("manifest_sha256") is not None
                    and seal.get("manifest_sha256") != man_a.get("sha256")):
                errors.append("seal.manifest_sha256 与 generation_manifest 不符")
            if (ar.get("counts") or {}) != (seal.get("counts") or {}):
                errors.append("audit_report counts 与 seal 不一致")
            replay_checks, _ctx = run_single_checks(root, out)
            failed_replay = [c.get("id") for c in replay_checks if not c.get("ok")]
            if failed_replay:
                errors.append("独立审计重放失败：" + ",".join(str(x) for x in failed_replay[:8]))
            else:
                recorded = sorted(
                    (str(c.get("id")), bool(c.get("ok")))
                    for c in ar.get("checks") or [] if isinstance(c, dict))
                replayed = sorted(
                    (str(c.get("id")), bool(c.get("ok"))) for c in replay_checks)
                if recorded != replayed:
                    errors.append("audit_report 检查集与重放不一致")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"audit_report 校验异常：{type(exc).__name__}: {exc}")

    ver_path = root / "VERSION"
    if ver_path.is_file() and seal.get("version") != ver_path.read_text(encoding="utf-8").strip():
        errors.append("seal version 与仓库 VERSION 不一致")

    ds_path = out / C.DELIVERY_STATE_NAME
    ds: dict[str, Any] = {}
    if not ds_path.is_file():
        errors.append("缺少 delivery_state.json")
    else:
        try:
            parsed_ds = json.loads(ds_path.read_text(encoding="utf-8"))
            if not isinstance(parsed_ds, dict):
                raise ValueError("不是 JSON 对象")
            ds = parsed_ds
            if ds.get("schema") != C.SCHEMA_DELIVERY_STATE:
                errors.append("delivery_state schema 非法")
            if (ds.get("report_key") != seal.get("report_key")
                    or ds.get("generation_id") != seal.get("generation_id")):
                errors.append("delivery_state 与 seal 的 report_key/generation_id 不一致")
            if ds.get("seal_sha256") != C.sha256_bytes(seal_bytes):
                errors.append("delivery_state.seal_sha256 与当前 seal 不符")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"delivery_state 不可解析：{type(exc).__name__}")
            ds = {}

    pre_integrity = not errors
    try:
        import anchor_manager
        anchor = anchor_manager.verify_current(root, out, seal)
    except Exception as exc:  # noqa: BLE001
        anchor = {"ok": False, "anchor_state": "unavailable", "anchored": False,
                  "delivery_state": "invalid", "errors": [str(exc)]}
    anchor_state = str(anchor.get("anchor_state") or "unavailable")
    bad_anchor_states = {"mismatch", "rollback_suspected", "revoked", "superseded"}
    anchor_ok = bool(anchor.get("ok")) and anchor_state not in bad_anchor_states

    ds_anchor_errors: list[str] = []
    if ds and pre_integrity:
        if anchor.get("anchored") is True:
            if ds.get("anchored") is not True or ds.get("delivery_state") != "sealed_anchored":
                ds_anchor_errors.append("delivery_state 未如实记录已锚定（与锚回执不一致）")
        elif anchor_state == "unanchored" and anchor_ok:
            if ds.get("anchored") is not False or ds.get("delivery_state") != "sealed_unanchored":
                ds_anchor_errors.append("delivery_state 未如实记录未锚定")
        elif anchor_state in bad_anchor_states:
            pass
    integrity_ok = not errors and not ds_anchor_errors
    all_errors = list(errors) + list(ds_anchor_errors)
    if anchor_state in bad_anchor_states:
        all_errors.extend(str(e) for e in (anchor.get("errors") or [anchor_state]))

    ok = False
    if integrity_ok and anchor.get("anchored") is True and anchor_ok:
        delivery_state = "sealed_anchored"
        ok = True
    elif integrity_ok and anchor_state == "unanchored" and anchor_ok:
        delivery_state = "sealed_unanchored"
        ok = True
    elif integrity_ok and anchor_state == "unavailable":
        delivery_state = "sealed_unanchored"
        ok = False
        all_errors.extend(str(e) for e in (
            anchor.get("errors") or ["锚不可用：只能 sealed_unanchored，禁止清理/称已锚定"]))
    else:
        delivery_state = "invalid"
        ok = False

    # v468: pure release-version / checker-digest drift (content & replay otherwise
    # intact) is classified honestly instead of being indistinguishable from tamper.
    _version_prefixes = ("checker_sha256", "plan_sha256", "seal version")
    _version_drift_only = bool(
        errors and not ds_anchor_errors and all(
            str(e).startswith(_version_prefixes) or str(e) == "独立审计重放失败：version.match"
            for e in errors))
    base.update({
        "ok": bool(ok and integrity_ok),
        "integrity_ok": bool(integrity_ok),
        "passed": bool(ok and integrity_ok),
        "delivery_state": delivery_state,
        "anchor_state": anchor_state,
        "anchored": bool(anchor.get("anchored")),
        "anchor": anchor,
        "legacy": False,
        "errors": all_errors,
        "checks": replay_checks,
        "version_drift_only": bool(_version_drift_only),
        "content_integrity_ok": bool(integrity_ok or _version_drift_only),
        "seal_sha256": C.sha256_bytes(seal_bytes),
    })
    return base


# ---------------------------------------------------------------------------
# CLI（用于只读快照上的独立子进程审计与人工验证）
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raw = list(sys.argv[1:] if argv is None else argv)
    issue = "--issue" in raw
    args = [a for a in raw if a != "--issue"]
    if len(args) >= 2:
        root = pathlib.Path(args[0])
        out = pathlib.Path(args[1])
    elif len(args) == 1:
        root = pathlib.Path(__file__).resolve().parent
        out = pathlib.Path(args[0])
    else:
        print("用法: python single_delivery.py <root> <out_dir> [--issue]", file=sys.stderr)
        return 2
    root, out = root.resolve(), out.resolve()
    if not issue and (out / C.SEAL_NAME).is_file():
        detail = verify_single_report(root, out)
        print(json.dumps({"passed": bool(detail.get("ok")),
                          "delivery_state": detail.get("delivery_state"),
                          "anchor_state": detail.get("anchor_state"),
                          "errors": (detail.get("errors") or [])[:10]}, ensure_ascii=False))
        return 0 if detail.get("ok") else 1
    rep = single_audit(root, out)
    print(json.dumps({"passed": rep.get("passed"),
                      "checks": [c.get("id") for c in rep.get("checks", []) if not c.get("ok")],
                      "seal_issued": rep.get("seal_issued")}, ensure_ascii=False))
    return 0 if rep.get("passed") else 1


if __name__ == "__main__":
    try:
        import config as _config
        _config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
