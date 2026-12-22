# -*- coding: utf-8 -*-
"""v446 两阶段交付的生产器侧：暂存/冻结清单、提交给独立审计器、失败回滚。

生产器只构建工件与 `generation_manifest.json`，**不写 seal.json、不签发 PASS**。
独立审计器 `report_audit.audit()` 只读同一批字节，全部通过后才写
`audit_report.json` 并原子签发 seal；发布/锚管理器随后写锚回执。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import tempfile
import uuid
from typing import Any

import p1a_raw_receipts
import report_contract as C


def _report_day(out_dir: pathlib.Path, day: str | None = None) -> str:
    if day:
        return str(day)
    reports = sorted(out_dir.glob("估值分布与选指报告_*.html"))
    if len(reports) == 1:
        import re
        m = re.search(r"_(\d{4})-(\d{2})-(\d{2})\.html$", reports[0].name)
        if m:
            return "".join(m.groups())
    return out_dir.name


def _embedded(html_text: str) -> tuple[dict[str, str], list[str]]:
    import re
    result: dict[str, str] = {}
    errors: list[str] = []
    for role, script_id in C.EMBED_SCRIPTS.items():
        m = re.search(
            r'<script[^>]*id=["\']' + re.escape(script_id) + r'["\'][^>]*>(.*?)</script>',
            html_text, re.S)
        if not m:
            errors.append(f"缺少内嵌文档 {script_id}")
            continue
        try:
            sub = json.loads(m.group(1))
            if not isinstance(sub, str):
                raise ValueError("内嵌文档不是字符串")
            result[role] = C.sha256_text(sub)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"内嵌文档 {script_id} 解析失败：{type(exc).__name__}")
    return result, errors


GENERATED_IGNORE = frozenset({
    C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME, C.MANIFEST_NAME,
    C.ANCHOR_RECEIPT_NAME, C.DELIVERY_STATE_NAME, C.BUILDING_NAME,
    "delivery_state.json.tmp", "seal.json.tmp", "audit_report.json.tmp",
})


def artifact_paths(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> list[pathlib.Path]:
    """受管工件集合：根 atlas 元数据 + screen/distribution 下的文本证据。"""
    root, out_dir = root.resolve(), out_dir.resolve()
    paths = [
        out_dir / "build_info.json",
        out_dir / ".atlas_meta.json",
        out_dir / "README.txt",
        out_dir / C.KEY_VALUES_NAME,
        out_dir / C.CLAIMS_NAME,
        out_dir / "source_receipts.json",
        out_dir / "p1a_raw_receipts.json",
        out_dir / p1a_raw_receipts.ARCHIVE_MANIFEST_NAME,
        out_dir / "calendar_provenance_report.json",
    ]
    _cal_src = out_dir / "calendar_sources"
    if _cal_src.is_dir():
        paths += sorted(p for p in _cal_src.rglob("*") if p.is_file())
    for sub in ("reports_screen", "reports_distribution"):
        d = root / sub / day
        if d.is_dir():
            paths += sorted(p for p in d.iterdir()
                            if p.is_file() and p.name not in GENERATED_IGNORE
                            and p.suffix.lower() in (".json", ".csv", ".md", ".txt", ".gz"))
    return [p for p in paths if p.is_file()]
    # 注意：不在这里包含 generation_manifest.json；清单不能自含自身哈希。


def _collect_ids(artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    return {a["role"]: a for a in artifacts}


def build_manifest(root: pathlib.Path, out_dir: pathlib.Path, *,
                   day: str | None = None, guard: "GenerationGuard | None" = None) -> dict[str, Any]:
    """写 generation_manifest.json（生产器侧，不含 seal/audit 结果）。"""
    root, out_dir = root.resolve(), out_dir.resolve()
    reports = sorted(out_dir.glob("估值分布与选指报告_*.html"))
    if len(reports) != 1:
        raise RuntimeError(f"最终报告数量异常：{len(reports)}")
    report = reports[0]
    day = _report_day(out_dir, day)
    report_bytes = report.read_bytes()
    report_text = report_bytes.decode("utf-8")
    embedded, emb_err = _embedded(report_text)
    if emb_err:
        raise RuntimeError("；".join(emb_err))
    results = json.loads((root / "reports_screen" / day / "results.json").read_text(encoding="utf-8"))
    counts = results.get("counts") or {}
    artifacts: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for p in artifact_paths(root, out_dir, day):
        role = C.role_for(root, p, out_dir, day)
        if role is None:
            raise RuntimeError(f"工件不在受管目录或路径非法：{p}")
        if role in seen_roles:
            raise RuntimeError(f"artifact role 重复：{role}")
        if C.is_link_like(p) or any(C.is_link_like(q) for q in p.parents if q != root and root in q.parents):
            raise RuntimeError(f"工件路径包含符号链接/联接：{p}")
        seen_roles.add(role)
        artifacts.append({
            "role": role,
            "path": p.resolve().relative_to(root).as_posix(),
            "bytes": p.stat().st_size,
            "sha256": C.sha256_file(p),
        })
    artifacts.sort(key=lambda x: x["role"])
    build_info = json.loads((out_dir / "build_info.json").read_text(encoding="utf-8"))
    key_values_sha = C.sha256_file(out_dir / C.KEY_VALUES_NAME)
    claims_sha = C.sha256_file(out_dir / C.CLAIMS_NAME)
    report_info = {"path": report.resolve().relative_to(root).as_posix(),
                   "bytes": len(report_bytes), "sha256": C.sha256_bytes(report_bytes)}
    root_sha = C.snapshot_root_sha256(report_info, embedded, artifacts)
    old_gen_id = None
    supersedes = None
    if guard is not None:
        old_gen_id = guard.old_generation_id
        supersedes = guard.supersedes_seal_sha256
    now = dt.datetime.now().astimezone()
    generation_id = f"{day}-{build_info.get('build_id', '')}-{now:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"
    manifest = {
        "schema": C.SCHEMA_MANIFEST,
        "producer": "report_delivery/v446",
        "generation_id": generation_id,
        "report_key": f"atlas/{day}",
        "build_id": build_info.get("build_id") or "",
        "version": (root / "VERSION").read_text(encoding="utf-8").strip(),
        "report_date": day,
        "data_cutoff": counts.get("data_cutoff"),
        "targets": build_info.get("targets") or {},
        "params_hash": results.get("params_hash") or "",
        "counts": counts,
        "report": report_info,
        "embedded": embedded,
        "artifacts": artifacts,
        "input_snapshot_root_sha256": root_sha,
        "key_values_sha256": key_values_sha,
        "claims_sha256": claims_sha,
        "supersedes_seal_sha256": supersedes,
        "anchor_requirement": "external_ci_attestation_or_signed_receipt",
        "created_at": now.isoformat(timespec="seconds"),
    }
    mp = out_dir / C.MANIFEST_NAME
    tmp = out_dir / (C.MANIFEST_NAME + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    if mp.exists():
        C.set_readonly(mp, False)
    os.replace(tmp, mp)
    # 冻结：只读位只是补充；审计器/验证器仍逐字节核对同一快照。
    for p in [report] + [root / a["path"] for a in artifacts] + [mp]:
        C.set_readonly(p, True)
    return manifest


class GenerationGuard:
    """一次 atlas 生成的暂存/回滚上下文（不签发任何 PASS）。"""

    def __init__(self, root: pathlib.Path, out_dir: pathlib.Path):
        self.root = pathlib.Path(root).resolve()
        self.out = pathlib.Path(out_dir).resolve()
        self.backup_dir: pathlib.Path | None = None
        self.backed: dict[str, bytes] = {}
        self.modes: dict[str, int] = {}
        self.old_generation_id: str | None = None
        self.old_seal_sha256: str | None = None
        self.supersedes_seal_sha256: str | None = None
        self.building = False

    def begin(self) -> "GenerationGuard":
        self.out.mkdir(parents=True, exist_ok=True)
        seal_path = self.out / C.SEAL_NAME
        seal: dict[str, Any] | None = None
        if seal_path.is_file():
            try:
                seal = json.loads(seal_path.read_text(encoding="utf-8"))
                if isinstance(seal, dict):
                    self.old_generation_id = seal.get("generation_id")
                    self.supersedes_seal_sha256 = C.sha256_file(seal_path)
            except Exception:  # noqa: BLE001
                pass
            # 备份旧封存包（含报告/全部附件/审计报告/交付状态），失败可恢复。
            self.backup_dir = pathlib.Path(tempfile.mkdtemp(prefix=f"iia-rollback-{self.out.name}-"))
            candidates = [seal_path]
            if isinstance(seal, dict):
                rels = [str((seal.get("report") or {}).get("path") or "")]
                rels += [str(a.get("path") or "") for a in (seal.get("artifacts") or [])]
                for extra in (C.AUDIT_NAME, C.DELIVERY_STATE_NAME, C.ANCHOR_RECEIPT_NAME,
                              C.MANIFEST_NAME, C.CLAIMS_NAME):
                    rels.append((self.out / extra).resolve().relative_to(self.root).as_posix()
                                if self.out.resolve().is_relative_to(self.root) else "")
                for rel in rels:
                    p = C.safe_relpath(self.root, rel)
                    if p is not None and p.is_file() and not C.is_link_like(p):
                        candidates.append(p)
            for p in candidates:
                if not p.is_file():
                    continue
                try:
                    rel = p.resolve().relative_to(self.root).as_posix()
                except ValueError:
                    continue
                if rel in self.backed:
                    continue
                try:
                    self.modes[rel] = p.stat().st_mode
                    self.backed[rel] = p.read_bytes()
                    C.set_readonly(p, False)
                    dst = self.backup_dir / pathlib.Path(*pathlib.PurePosixPath(rel).parts)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(self.backed[rel])
                except OSError:
                    continue
        # 失效旧 seal/审计/交付状态，并标记 .building；旧 current 仍在锚账本中，
        # 但任何缺 seal/.building 的组不可交付，直到新审计成功并锚定。
        for name in (C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME,
                     C.DELIVERY_STATE_NAME, C.ANCHOR_RECEIPT_NAME, C.MANIFEST_NAME):
            p = self.out / name
            if p.exists():
                C.set_readonly(p, False)
                try:
                    p.unlink()
                except OSError:
                    pass
        self.seal_backup_sha = self.backed.get(
            self.out.joinpath(C.SEAL_NAME).resolve().relative_to(self.root).as_posix()) \
            if self.out.resolve().is_relative_to(self.root) else None
        marker = {"schema": "iia-building/1", "pid": os.getpid(),
                  "started_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                  "old_generation_id": self.old_generation_id,
                  "supersedes_seal_sha256": self.supersedes_seal_sha256}
        bp = self.out / C.BUILDING_NAME
        if bp.exists():
            C.set_readonly(bp, False)
        bp.write_text(json.dumps(marker, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        self.building = True
        return self

    def commit(self) -> None:
        """新代已签发并完成锚管理：清掉 .building/备份。"""
        bp = self.out / C.BUILDING_NAME
        if bp.exists():
            C.set_readonly(bp, False)
            try:
                bp.unlink()
            except OSError:
                pass
        self.building = False
        if self.backup_dir is not None:
            shutil.rmtree(self.backup_dir, ignore_errors=True)
            self.backup_dir = None

    def abort(self) -> None:
        """新代失败：恢复旧封存包/旧 seal，去掉本次新 seal 与 .building。"""
        if self.backup_dir is not None:
            # 恢复旧封存包全部字节（seal/audit/报告/附件/claims），再清理旧包没有的新产物。
            if self.backed:
                for rel, data in self.backed.items():
                    dst = self.root / pathlib.Path(*pathlib.PurePosixPath(rel).parts)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    C.set_readonly(dst, False)
                    dst.write_bytes(data)
                    try:
                        os.chmod(dst, self.modes.get(rel, dst.stat().st_mode))
                    except OSError:
                        pass
            backed_rels = set(self.backed)
            for name in (C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME,
                         C.MANIFEST_NAME, C.DELIVERY_STATE_NAME, C.ANCHOR_RECEIPT_NAME,
                         C.CLAIMS_NAME, C.BUILDING_NAME):
                p = self.out / name
                try:
                    rel = p.resolve().relative_to(self.root).as_posix()
                except ValueError:
                    rel = ""
                if rel in backed_rels:
                    continue
                if p.exists():
                    C.set_readonly(p, False)
                    try:
                        p.unlink()
                    except OSError:
                        pass
            shutil.rmtree(self.backup_dir, ignore_errors=True)
            self.backup_dir = None
        else:
            for name in (C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME,
                         C.MANIFEST_NAME, C.DELIVERY_STATE_NAME, C.ANCHOR_RECEIPT_NAME,
                         C.BUILDING_NAME):
                p = self.out / name
                if p.exists():
                    C.set_readonly(p, False)
                    try:
                        p.unlink()
                    except OSError:
                        pass
        self.building = False


def begin_build(root: pathlib.Path, out_dir: pathlib.Path) -> GenerationGuard:
    return GenerationGuard(root, out_dir).begin()


def finalize_generation(root: pathlib.Path, out_dir: pathlib.Path, *,
                        day: str | None = None,
                        guard: GenerationGuard | None = None) -> dict[str, Any]:
    """生产器收尾：冻结清单 → 独立审计器签发 → 发布/锚管理器锚定。"""
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    manifest = build_manifest(root, out_dir, day=day, guard=guard)
    import report_audit
    audit = report_audit.audit(root, out_dir)  # 唯一签发入口；通过才会产生 seal
    result: dict[str, Any] = {"passed": bool(audit.get("passed")), "audit": audit,
                              "manifest": manifest,
                              "delivery_state": "invalid"}
    if not result["passed"]:
        return result
    try:
        import anchor_manager
        anch = anchor_manager.anchor_generation(root, out_dir, guard=guard)
        result["anchor"] = anch
        result["delivery_state"] = anch.get("delivery_state", "sealed_unanchored")
    except Exception as exc:  # noqa: BLE001 - 锚不可用允许 sealed_unanchored，不伪装已锚定
        result["anchor"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        result["delivery_state"] = "sealed_unanchored"
    # 审计/签发成功；锚失败不撤销 seal，但只允许标 sealed_unanchored。
    bp = out_dir / C.BUILDING_NAME
    if bp.exists():
        C.set_readonly(bp, False)
        try:
            bp.unlink()
        except OSError:
            pass
    if guard is not None:
        guard.building = False
    return result


_ORIGINAL_FINALIZE = finalize_generation


# ---------------------------------------------------------------------------
# v460：规划 §3.2 的冻结协议 —— 只读 generation 快照 + 原子发布
# ---------------------------------------------------------------------------
SNAPSHOT_DIRS = ("reports_atlas", "reports_screen", "reports_distribution")
SNAPSHOT_EXCLUDE = frozenset({
    C.SEAL_NAME, C.AUDIT_NAME, C.AUDIT_FAILURE_NAME, C.DELIVERY_STATE_NAME,
    C.ANCHOR_RECEIPT_NAME, C.BUILDING_NAME, "seal.json.tmp", "audit_report.json.tmp",
    "delivery_state.json.tmp", "anchor_receipt.json.tmp",
})


def generations_root(root: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(root).resolve().parent / ".iia_generations"


def _make_readonly_tree(path: pathlib.Path) -> None:
    for p in sorted(path.rglob("*"), reverse=True):
        if p.is_file() and not C.is_link_like(p):
            C.set_readonly(p, True)


def _remove_tree_force(path: pathlib.Path) -> None:
    """Windows 只读文件也能清理的目录删除（仅用于已退役的临时快照）。"""
    try:
        for p in path.rglob("*"):
            if p.is_file():
                try:
                    C.set_readonly(p, False)
                except OSError:
                    pass
    except OSError:
        pass
    shutil.rmtree(path, ignore_errors=True)


def _copy_referenced_trace_archive(root: pathlib.Path, out_dir: pathlib.Path,
                                   base: pathlib.Path) -> None:
    """v470 M3：把 P1a raw ledger 的 archive_rel 指向的 trace 归档复制进快照。

    快照审计必须自包含，不能靠 live 的 ``.iia_traces`` 或 ``IIA_P1A_TRACE_DIR``。
    复制的归档与仓库同相对路径（``<base>/.iia_traces/<name>``），这样
    ``p1a_raw_receipts.resolve_archive_dir(snapshot_root, archive_rel)`` 优先命中
    快照内冻结字节。归档缺失/越界/含链接时不复制（审计会按 archive_missing 失败），
    不会静默用 live 归档补位。
    """
    pr_path = out_dir / "p1a_raw_receipts.json"
    if not pr_path.is_file() or C.is_link_like(pr_path):
        return
    try:
        obj = json.loads(pr_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    archive_rel = str(obj.get("archive_rel") or "") if isinstance(obj, dict) else ""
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
    if dst.exists():
        return
    shutil.copytree(src, dst)


def freeze_generation(root: pathlib.Path, out_dir: pathlib.Path,
                      manifest: dict[str, Any]) -> pathlib.Path:
    """把已构建工件复制为独立只读快照（同一卷，原子发布前置）。

    返回 snapshot_root；快照保持与仓库相同的相对路径，包含 VERSION、审计器
    依赖的 checker 源码、冻结规划以及三组 reports_* 工件。复制完成后逐文件
    重新校验清单 bytes/sha256，随后整树置只读；旧 live 目录直到发布前不动。
    """
    import hashlib
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    day = out_dir.name
    gen = str(manifest.get("generation_id") or "")
    if not gen:
        raise RuntimeError("generation_manifest 缺少 generation_id，拒绝冻结")
    base = generations_root(root) / f"{gen}-{uuid.uuid4().hex[:8]}"
    base.mkdir(parents=True, exist_ok=False)
    try:
        for sub in SNAPSHOT_DIRS:
            src = root / sub / day
            dst = base / sub / day
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                    *sorted(SNAPSHOT_EXCLUDE), "*.tmp", ".snapshot-*"))
            elif src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        for name in ("VERSION", "market_calendar.json", C.PLAN_RELPATH,
                     C.LEGACY_PLAN_RELPATH, *C.CHECKER_FILES):
            src = root / name
            if src.is_file():
                dst = base / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        # v461：独立审计在子进程中从快照运行，需冻结全部根模块（不止 checker 常量）。
        for src in root.glob("*.py"):
            dst = base / src.name
            if not dst.exists():
                shutil.copy2(src, dst)
        # v470 M3：复制 P1a ledger 引用的 trace raw 归档，审计/离线复核不依赖 env/live。
        _copy_referenced_trace_archive(root, out_dir, base)
        # 清单中的所有工件必须在快照中逐字节一致（冻结不是仅 hash 复核）。
        for a in manifest.get("artifacts") or []:
            rel = str(a.get("path") or "")
            p = C.safe_relpath(base, rel)
            if p is None or not p.is_file():
                raise RuntimeError(f"冻结快照缺少工件：{rel}")
            data = p.read_bytes()
            if len(data) != a.get("bytes") or hashlib.sha256(data).hexdigest() != a.get("sha256"):
                raise RuntimeError(f"冻结快照工件哈希不符：{rel}")
        rp = C.safe_relpath(base, str((manifest.get("report") or {}).get("path") or ""))
        if rp is None or not rp.is_file():
            raise RuntimeError("冻结快照缺少最终报告")
        _make_readonly_tree(base)
        return base
    except Exception:
        _remove_tree_force(base)
        raise


def publish_snapshot(root: pathlib.Path, out_dir: pathlib.Path,
                     snapshot_root: pathlib.Path) -> dict[str, Any]:
    """把已审计/签发的只读快照原子换入 live；失败则把旧目录换回。"""
    root, out_dir, snapshot_root = (
        pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve(),
        pathlib.Path(snapshot_root).resolve())
    day = out_dir.name
    retired = snapshot_root / "_retired"
    moved_old: list[tuple[pathlib.Path, pathlib.Path]] = []
    moved_new: list[tuple[pathlib.Path, pathlib.Path]] = []
    try:
        for sub in SNAPSHOT_DIRS:
            live = root / sub / day
            snap = snapshot_root / sub / day
            if not snap.is_dir():
                continue
            if live.exists():
                old = retired / sub
                old.parent.mkdir(parents=True, exist_ok=True)
                os.replace(live, old)
                moved_old.append((live, old))
            os.replace(snap, live)
            moved_new.append((live, snap))
        return {"mode": "readonly-generation-copy+atomic-dir-swap",
                "swapped": [str(p.relative_to(root)) for p, _ in moved_new],
                "snapshot": str(snapshot_root)}
    except Exception:
        for live, snap in reversed(moved_new):
            try:
                os.replace(live, snap)
            except OSError:
                pass
        for live, old in reversed(moved_old):
            try:
                os.replace(old, live)
            except OSError:
                pass
        raise


def _quarantine_new_live(root: pathlib.Path, snapshot_root: pathlib.Path,
                         day: str) -> None:
    """锚失败且存在旧代时：把刚发布的新 live 移出，由 guard.abort 恢复旧文件集。"""
    target = snapshot_root / "_rolled_back"
    for sub in SNAPSHOT_DIRS:
        live = root / sub / day
        if live.exists():
            dst = target / sub
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(live, dst)


def finalize_generation_snapshot(root: pathlib.Path, out_dir: pathlib.Path, *,
                                 day: str | None = None,
                                 guard: GenerationGuard | None = None) -> dict[str, Any]:
    """v460 正式路径：构建清单 → 只读 generation 快照 → 快照上独立审计签发
    → 原子换入 live → 外部锚定。"""
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    manifest = build_manifest(root, out_dir, day=day, guard=guard)
    snap_root: pathlib.Path | None = None
    try:
        snap_root = freeze_generation(root, out_dir, manifest)
        snap_out = snap_root / out_dir.relative_to(root)
        if os.environ.get("IIA_AUDIT_INPROCESS", "").strip() == "1":
            import report_audit
            audit = report_audit.audit(snap_root, snap_out)
        else:
            import subprocess
            import sys
            env = dict(os.environ)
            env["PYTHONUTF8"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-B", str(snap_root / "report_audit.py"),
                 str(snap_root), str(snap_out), "--issue"],
                cwd=str(snap_root), env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=600)
            audit = {}
            for fname in ("audit_report.json", "audit_failure.json"):
                ap = snap_out / fname
                if ap.is_file():
                    try:
                        audit = json.loads(ap.read_text(encoding="utf-8"))
                    except Exception:  # noqa: BLE001
                        audit = {}
                    break
            if not isinstance(audit, dict) or "passed" not in audit:
                audit = {"passed": False, "checks": [],
                         "error": f"independent auditor subprocess failed rc={proc.returncode}: "
                                  f"{(proc.stderr or proc.stdout)[-500:]}"}
            audit["seal_issued"] = bool((snap_out / C.SEAL_NAME).is_file())
        result: dict[str, Any] = {"passed": bool(audit.get("passed")), "audit": audit,
                                  "manifest": manifest, "delivery_state": "invalid",
                                  "snapshot": {"mode": "readonly-generation-copy",
                                               "frozen": True,
                                               "generation_id": manifest.get("generation_id")}}
        if not result["passed"]:
            return result
        result["publication"] = publish_snapshot(root, out_dir, snap_root)
        anchor_ok = False
        try:
            import anchor_manager
            anch = anchor_manager.anchor_generation(root, out_dir, guard=guard)
            result["anchor"] = anch
            result["delivery_state"] = anch.get("delivery_state", "sealed_unanchored")
            anchor_ok = bool(isinstance(anch, dict) and anch.get("ok") is True
                             and anch.get("anchored") is True)
        except Exception as exc:  # noqa: BLE001
            result["anchor"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            result["delivery_state"] = "sealed_unanchored"
        if not anchor_ok and guard is not None and getattr(guard, "backup_dir", None) is not None:
            # v461：新锚未成功前旧 current 保持 current；撤销本次 live 发布，
            # 由调用方 guard.abort() 从完整备份恢复旧 seal/附件。
            _quarantine_new_live(root, snap_root, out_dir.name)
            result["rolled_back"] = True
            result["delivery_state"] = "rolled_back_old_current"
            if guard is not None:
                guard.building = True
            return result
        bp = out_dir / C.BUILDING_NAME
        if bp.exists():
            C.set_readonly(bp, False)
            try:
                bp.unlink()
            except OSError:
                pass
        if guard is not None:
            guard.building = False
        return result
    finally:
        if snap_root is not None and snap_root.exists():
            # 只删除快照目录里残留的旧代备份/临时文件；live 已是（或仍为）原目录。
            _remove_tree_force(snap_root)


# v460：生产正式入口转用快照协议；旧函数保留为兼容别名（测试/直接调用）。
finalize_generation = finalize_generation_snapshot
