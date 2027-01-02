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
import re
import shutil
import tempfile
import uuid
from typing import Any

import p1a_raw_receipts
import delivery_core
import derived_evidence
import evidence_store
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

#: 仅测试使用的显式开关：必须同时设置 IIA_AUDIT_INPROCESS=1 才能让 atlas
#: 交付审计在本进程内运行。生产/正式路径只接受冻结快照上的独立子进程审计；
#: 单独设置旧变量 IIA_AUDIT_INPROCESS 不再能够绕过子进程隔离。
TEST_INPROCESS_ENV = "IIA_ATLAS_AUDIT_INPROCESS_FOR_TESTS"


def artifact_paths(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> list[pathlib.Path]:
    """受管工件集合：根 atlas 元数据 + screen/distribution 下的文本证据。"""
    root, out_dir = root.resolve(), out_dir.resolve()
    paths = [
        out_dir / "build_info.json",
        out_dir / ".atlas_meta.json",
        out_dir / "README.txt",
        out_dir / C.KEY_VALUES_NAME,
        out_dir / C.CLAIMS_NAME,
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
    try:
        _ver_num: int | None = int((root / "VERSION").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        _ver_num = None
    _artifact_inputs = []
    for p in artifact_paths(root, out_dir, day):
        role = C.role_for(root, p, out_dir, day)
        if role is None:
            raise RuntimeError(f"工件不在受管目录或路径非法：{p}")
        _artifact_inputs.append((p, role))
    _has_history_full = any(
        r == derived_evidence.HISTORY_FULL_ROLE
        and derived_evidence.should_derive(r, _ver_num)
        for _p, r in _artifact_inputs)
    _has_history_manifest_full = any(
        r == derived_evidence.HISTORY_MANIFEST_ROLE
        and derived_evidence.should_derive_history_manifest(r, _ver_num)
        for _p, r in _artifact_inputs)
    for p, role in _artifact_inputs:
        if (role == derived_evidence.HISTORY_REF_ROLE and _has_history_full):
            # 旧引用文件会在本次由生产派生文件重新生成，跳过重复角色。
            continue
        if (role == derived_evidence.HISTORY_MANIFEST_ROLE
                and p.name == derived_evidence.HISTORY_MANIFEST_META_FILENAME
                and _has_history_manifest_full):
            continue
        if role in seen_roles:
            raise RuntimeError(f"artifact role 重复：{role}")
        if C.is_link_like(p) or any(C.is_link_like(q) for q in p.parents if q != root and root in q.parents):
            raise RuntimeError(f"工件路径包含符号链接/联接：{p}")
        seen_roles.add(role)
        if derived_evidence.should_derive(role, _ver_num):
            ref = derived_evidence.make_history_ref(p)
            ref_path = p.with_name(derived_evidence.HISTORY_REF_FILENAME)
            ref_path.write_text(
                json.dumps(ref, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                encoding="utf-8", newline="\n")
            artifacts.append({
                "role": derived_evidence.HISTORY_REF_ROLE,
                "path": ref_path.resolve().relative_to(root).as_posix(),
                "bytes": ref_path.stat().st_size,
                "sha256": C.sha256_file(ref_path),
            })
        elif derived_evidence.should_derive_history_manifest(role, _ver_num):
            meta = derived_evidence.make_history_manifest_ref(p)
            meta_path = p.with_name(derived_evidence.HISTORY_MANIFEST_META_FILENAME)
            meta_path.write_text(
                json.dumps(meta, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8", newline="\n")
            artifacts.append({
                "role": role,
                "path": meta_path.resolve().relative_to(root).as_posix(),
                "bytes": meta_path.stat().st_size,
                "sha256": C.sha256_file(meta_path),
            })
        elif evidence_store.should_externalize(role, _ver_num):
            stored = evidence_store.store_file(root, p)
            artifacts.append({
                "role": role,
                "path": stored["path"],
                "bytes": stored["bytes"],
                "sha256": stored["sha256"],
            })
        else:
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
    # v497：官方历史日历证据留在仓库，按内容指纹引用；快照不复制整包。
    try:
        import official_calendar_history as _OCH
        _ev_dir = root / "official_evidence" / "calendar_history"
        if _ev_dir.is_dir():
            manifest["official_evidence_ref"] = _OCH.evidence_ref(evidence_dir=_ev_dir)
    except Exception:  # noqa: BLE001
        manifest["official_evidence_ref"] = None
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


# ---------------------------------------------------------------------------
# v460：规划 §3.2 的冻结协议 —— 只读 generation 快照 + 原子发布
# ---------------------------------------------------------------------------
SNAPSHOT_DIRS = ("reports_atlas", "reports_screen", "reports_distribution")
SNAPSHOT_EXCLUDE = delivery_core.SNAPSHOT_EXCLUDE
FAILURE_ARCHIVE_DIR = "reports_failed"
FAILURE_RECEIPT_NAME = "failure_archive.json"
# v49x：失败归档改为“仅引用”格式，不再内嵌 snapshot/ 副本。
FAILURE_ARCHIVE_SCHEMA = "iia-audit-failure-archive/2"


generations_root = delivery_core.generations_root
_make_readonly_tree = delivery_core.make_readonly_tree
_remove_tree_force = delivery_core.remove_tree_force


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
        for name in ("VERSION", "market_calendar.json", "market_calendar_hk.json",
                     "market_holidays.json", "historical_archive_reuse_authorization.json",
                     *C.CHECKER_FILES):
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
        # v497：官方历史开市日历证据按内容指纹引用，不再把 205MB 整包复制进
        # 每份报告快照；快照只写引用文件，审计从仓库证据包验证。
        _ev_ref = manifest.get("official_evidence_ref")
        if isinstance(_ev_ref, dict):
            _ev_dst = base / "official_evidence" / "calendar_history_ref.json"
            _ev_dst.parent.mkdir(parents=True, exist_ok=True)
            _ev_dst.write_text(json.dumps(_ev_ref, ensure_ascii=False,
                                          sort_keys=True, indent=1) + "\n",
                               encoding="utf-8", newline="\n")
        # v470 M3：复制 P1a ledger 引用的 trace raw 归档，审计/离线复核不依赖 env/live。
        _copy_referenced_trace_archive(root, out_dir, base)
        # v498：外部化证据从内容寻址仓复制进审计快照；快照报告目录不再带重复副本。
        evidence_store.prepare_snapshot_store(root, base, out_dir, manifest)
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


def _validate_issued_snapshot(snap_root: pathlib.Path, snap_out: pathlib.Path,
                              manifest: dict[str, Any], audit: Any,
                              *, returncode: int) -> list[str]:
    """发布前校验独立子进程真的完成了 seal，而不只是留下 passed 审计报告。

    与 single_delivery 同类的硬校验：子进程退出码、audit_report 与 seal 的
    互相绑定、seal 与 generation_manifest 的字段一致性缺一不可。审计通过
    但签发前崩溃/未写 seal 的快照不得发布。
    """
    issues: list[str] = []
    if returncode != 0:
        issues.append(f"审计子进程 returncode={returncode}")
    if not isinstance(audit, dict):
        return issues + ["审计结果不是对象"]
    if audit.get("passed") is not True:
        issues.append("audit.passed 非 True")
    if audit.get("seal_issued") is not True:
        issues.append("audit.seal_issued 非 True")
    mp = snap_out / C.MANIFEST_NAME
    try:
        manifest_bytes = mp.read_bytes()
    except OSError:
        manifest_bytes = b""
        issues.append("快照缺少 generation_manifest.json")
    manifest_sha = C.sha256_bytes(manifest_bytes)
    try:
        manifest_rel = mp.resolve().relative_to(snap_root.resolve()).as_posix()
    except ValueError:
        manifest_rel = ""
        issues.append("generation_manifest 不在快照根内")

    ap = snap_out / C.AUDIT_NAME
    audit_bytes = b""
    audit_obj: dict[str, Any] = {}
    if not ap.is_file():
        issues.append("audit_report.json 不存在")
    else:
        try:
            audit_bytes = ap.read_bytes()
            parsed = json.loads(audit_bytes.decode("utf-8"))
            if isinstance(parsed, dict):
                audit_obj = parsed
            else:
                issues.append("audit_report.json 非对象")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"audit_report.json 不可解析：{type(exc).__name__}")
    if audit_obj:
        if audit_obj.get("schema") != C.SCHEMA_AUDIT:
            issues.append("audit_report.schema 非法")
        if audit_obj.get("auditor") != C.AUDITOR_ID:
            issues.append("audit_report.auditor 非独立审计器")
        if audit_obj.get("audit_version") != C.AUDIT_VERSION:
            issues.append("audit_report.audit_version 非法")
        if audit_obj.get("passed") is not True:
            issues.append("audit_report.passed 非 True")
        ac = audit_obj.get("checks")
        if not isinstance(ac, list) or not ac or any(
                not isinstance(c, dict) or c.get("ok") is not True for c in ac):
            issues.append("audit_report.checks 为空或含失败项")
        inp = audit_obj.get("inputs") if isinstance(audit_obj.get("inputs"), dict) else {}
        expected_inputs = {
            "manifest_path": manifest_rel,
            "manifest_sha256": manifest_sha,
            "report_sha256": (manifest.get("report") or {}).get("sha256"),
            "artifact_count": len(manifest.get("artifacts") or []),
            "input_snapshot_root_sha256": manifest.get("input_snapshot_root_sha256"),
            "version": manifest.get("version"),
            "build_id": manifest.get("build_id"),
            "generation_id": manifest.get("generation_id"),
        }
        for key, want in expected_inputs.items():
            if inp.get(key) != want:
                issues.append(f"audit_report.inputs.{key} 与 manifest 不一致")

    sp = snap_out / C.SEAL_NAME
    seal_obj: dict[str, Any] = {}
    if not sp.is_file():
        issues.append("封存快照缺少 seal.json")
    else:
        try:
            parsed = json.loads(sp.read_bytes().decode("utf-8"))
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
        if seal_obj.get("hash_alg") != "sha256":
            issues.append("seal.hash_alg 非法")
        if seal_obj.get("bundle_root") != ".":
            issues.append("seal.bundle_root 非 .")
        for key in ("generation_id", "report_key", "build_id", "version", "report_date",
                    "data_cutoff", "targets", "params_hash", "input_snapshot_root_sha256",
                    "report", "embedded", "counts", "supersedes_seal_sha256"):
            if seal_obj.get(key) != manifest.get(key):
                issues.append(f"seal.{key} 与 manifest 不一致")
        audit_sha = C.sha256_bytes(audit_bytes)
        if seal_obj.get("audit_report_sha256") != audit_sha:
            issues.append("seal.audit_report_sha256 与 audit_report 不符")
        issuer = seal_obj.get("issuer") if isinstance(seal_obj.get("issuer"), dict) else {}
        if issuer.get("audit_report_sha256") != audit_sha:
            issues.append("seal.issuer.audit_report_sha256 与 audit_report 不符")
        if audit_obj:
            if audit_obj.get("checker_sha256") != seal_obj.get("checker_sha256"):
                issues.append("audit_report.checker_sha256 与 seal 不一致")
        if seal_obj.get("checker_sha256") != C.checker_sha256(snap_root):
            issues.append("seal.checker_sha256 与快照 checker 不符")
        expected_artifacts = list(manifest.get("artifacts") or [])
        expected_artifacts.append({
            "role": "atlas/generation_manifest.json",
            "path": manifest_rel,
            "bytes": len(manifest_bytes),
            "sha256": manifest_sha,
        })
        expected_artifacts.sort(key=lambda a: str(a.get("role")))
        if seal_obj.get("artifacts") != expected_artifacts:
            issues.append("seal.artifacts 与 manifest 闭包不一致")
    return issues


def failure_archive_root(root: pathlib.Path) -> pathlib.Path:
    """失败留档与正式 reports_* 目录分离；不会被 verify/hygiene 当报告扫描。"""
    return pathlib.Path(root).resolve() / FAILURE_ARCHIVE_DIR / "atlas"


def _archive_component(value: Any, fallback: str = "unknown") -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._")
    return text[:96] or fallback


def _archive_failed_audit(root: pathlib.Path, snap_root: pathlib.Path,
                          snap_out: pathlib.Path, manifest: dict[str, Any],
                          audit: dict[str, Any]) -> dict[str, Any]:
    """把失败审计轻量留档到 reports_failed/atlas/<day>/<unique>/。

    只在审计/签发失败且 live 尚未发布时调用。归档只写两个小 JSON：

    * ``audit_failure.json``：失败审计（来自快照或由 finalize 结果合成）；
    * ``failure_archive.json``：失败检查项、错误、版本/日期/generation_id，以及
      源快照、失败报告、generation_manifest 与证据工件的路径 + sha256 引用。

    失败报告 HTML/CSV、p1a raw、trace raw 与官方证据都不再复制；源快照仍由
    ``finalize_generation_snapshot`` 收尾清理。归档内不写 seal.json /
    audit_report.json，避免被误认为有效报告；正式报告目录与旧有效代不动。
    """
    root, snap_root, snap_out = (
        pathlib.Path(root).resolve(), pathlib.Path(snap_root).resolve(),
        pathlib.Path(snap_out).resolve(),
    )
    now = dt.datetime.now().astimezone()
    day = _archive_component(manifest.get("report_date") or snap_out.name, "unknown-day")
    gen = _archive_component(manifest.get("generation_id"), "unknown-generation")
    parent = failure_archive_root(root) / day
    staging: pathlib.Path | None = None

    def _source_ref(rel: Any, fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        """源快照内文件的路径 + 哈希引用；只读元数据，不复制内容。"""
        text = str(rel or "")
        ref: dict[str, Any] = {"snapshot_rel": text, "repo_rel": text,
                               "bytes": 0, "sha256": "", "present": False}
        if isinstance(fallback, dict):
            if isinstance(fallback.get("bytes"), int):
                ref["bytes"] = fallback["bytes"]
            if isinstance(fallback.get("sha256"), str):
                ref["sha256"] = fallback["sha256"]
        p = C.safe_relpath(snap_root, text) if text else None
        if p is not None and p.is_file():
            try:
                ref["bytes"] = p.stat().st_size
                ref["sha256"] = C.sha256_file(p)
                ref["present"] = True
            except OSError:
                ref["present"] = False
        return ref

    try:
        parent.mkdir(parents=True, exist_ok=True)
        leaf = f"{now:%Y%m%dT%H%M%S}-{gen}-{uuid.uuid4().hex[:8]}"
        staging = pathlib.Path(tempfile.mkdtemp(prefix=".tmp-failure-", dir=parent))

        raw_audit = audit if isinstance(audit, dict) else {}
        checks = raw_audit.get("checks") if isinstance(raw_audit.get("checks"), list) else []
        failed_checks = [str(c.get("id") or "?") for c in checks
                         if isinstance(c, dict) and not c.get("ok")]
        try:
            ap_snapshot_rel = (snap_out / C.AUDIT_FAILURE_NAME).resolve().relative_to(
                snap_root).as_posix()
        except (OSError, ValueError):
            ap_snapshot_rel = ""
        ap_src = C.safe_relpath(snap_root, ap_snapshot_rel) if ap_snapshot_rel else None
        if ap_src is not None and ap_src.is_file():
            ap_bytes = ap_src.read_bytes()
            ap_source = "snapshot_audit_failure"
        else:
            failure_doc = dict(raw_audit)
            failure_doc.update({
                "schema": C.SCHEMA_AUDIT_FAILURE,
                "passed": False,
                "seal_issued": False,
                "failed_checks": failed_checks,
            })
            ap_bytes = C.canonical_bytes(failure_doc)
            ap_source = "synthesized_from_finalize_result"
        # 归档根只放失败审计；不携带快照副本，也不写 audit_report/seal。
        (staging / C.AUDIT_FAILURE_NAME).write_bytes(ap_bytes)

        files: dict[str, dict[str, Any]] = {
            C.AUDIT_FAILURE_NAME: {
                "archive_rel": C.AUDIT_FAILURE_NAME,
                "bytes": len(ap_bytes), "sha256": C.sha256_bytes(ap_bytes),
                "source": ap_source,
            }
        }
        if ap_snapshot_rel and ap_source == "snapshot_audit_failure":
            files[C.AUDIT_FAILURE_NAME]["source_snapshot_rel"] = ap_snapshot_rel

        try:
            manifest_rel = (snap_out / C.MANIFEST_NAME).resolve().relative_to(
                snap_root).as_posix()
        except (OSError, ValueError):
            manifest_rel = ""
        report_rel = str((manifest.get("report") or {}).get("path") or "")
        report_ref = _source_ref(report_rel, manifest.get("report") or {})
        manifest_ref = _source_ref(manifest_rel)
        source_artifacts: list[dict[str, Any]] = []
        for art in manifest.get("artifacts") or []:
            if not isinstance(art, dict):
                continue
            rel = str(art.get("path") or "")
            if not rel:
                continue
            ref = _source_ref(rel, art)
            ref["role"] = str(art.get("role") or "")
            source_artifacts.append(ref)
        source_artifacts.sort(key=lambda x: (str(x.get("role") or ""),
                                             str(x.get("snapshot_rel") or "")))
        # 旧版 files 中会随失败归档复制的关键证据，现在只保留源路径/哈希引用。
        source_files: dict[str, dict[str, Any]] = {}
        for role in ("screen/selected.csv", "screen/report.md", "screen/results.json",
                     "atlas/key_values.json", "atlas/claims.json"):
            for ref in source_artifacts:
                if ref.get("role") == role:
                    source_files[role] = ref
                    break
        source_files["failed_report"] = report_ref
        source_files["generation_manifest"] = manifest_ref
        _official_ref = manifest.get("official_evidence_ref")
        source_official_evidence = {
            "snapshot_rel": "official_evidence/calendar_history_ref.json",
            "present": isinstance(_official_ref, dict),
            "ref": _official_ref,
            "manifest": {
                "present": isinstance(_official_ref, dict),
                "sha256": (_official_ref or {}).get("manifest_sha256"),
                "fingerprint": (_official_ref or {}).get("fingerprint"),
            },
        }
        source_trace: dict[str, Any] | None = None
        _p1a_ref = next(
            (r for r in source_artifacts
             if str(r.get("role") or "") == "atlas/p1a_raw_receipts.json"
             or pathlib.PurePosixPath(str(r.get("snapshot_rel") or "")).name
             == "p1a_raw_receipts.json"),
            None)
        if _p1a_ref is not None and _p1a_ref.get("present") is True:
            _p1a_path = C.safe_relpath(snap_root, str(_p1a_ref.get("snapshot_rel") or ""))
            if _p1a_path is not None:
                try:
                    with _p1a_path.open("r", encoding="utf-8", errors="replace") as _fh:
                        _head = _fh.read(256 * 1024)
                    _m = re.search(r'"archive_rel"\s*:\s*"([^"]+)"', _head)
                    _trace_dir = C.safe_relpath(snap_root, _m.group(1)) if _m else None
                    if _trace_dir is not None:
                        source_trace = {
                            "archive_rel": _m.group(1),
                            "present_in_snapshot": _trace_dir.is_dir(),
                            "copied": False,
                            "p1a_receipts": {
                                "role": _p1a_ref.get("role"),
                                "snapshot_rel": _p1a_ref.get("snapshot_rel"),
                                "bytes": _p1a_ref.get("bytes"),
                                "sha256": _p1a_ref.get("sha256"),
                            },
                        }
                except OSError:
                    source_trace = None

        try:
            snapshot_rel_to_root = snap_root.relative_to(root).as_posix()
        except ValueError:
            snapshot_rel_to_root = ""

        receipt = {
            "schema": FAILURE_ARCHIVE_SCHEMA,
            "trigger": "atlas_audit_failed",
            "archived_at": now.isoformat(timespec="seconds"),
            "report_key": manifest.get("report_key"),
            "report_date": manifest.get("report_date") or snap_out.name,
            "version": manifest.get("version"),
            "build_id": manifest.get("build_id"),
            "generation_id": manifest.get("generation_id"),
            "audit_passed": False,
            "seal_issued": False,
            "failed_checks": failed_checks,
            "audit_error": raw_audit.get("error"),
            "files": files,
            "snapshot_copied": False,
            "source_snapshot": {
                "path": str(snap_root),
                "root_rel": snapshot_rel_to_root,
                "generation_id": manifest.get("generation_id"),
                "copied": False,
                "exists_at_archive": snap_root.is_dir(),
            },
            "source_manifest": manifest_ref,
            "source_report": report_ref,
            "source_files": source_files,
            "source_artifacts": source_artifacts,
            "source_official_evidence": source_official_evidence,
            "source_trace": source_trace,
            "note": ("仅审计/签发失败留档；不是有效报告，不含 seal.json/audit_report.json。"
                     "失败报告、官方证据与 trace 未复制，仅保留源路径与哈希引用；"
                     "不参与 verify/hygiene/清理。"),
        }
        (staging / FAILURE_RECEIPT_NAME).write_text(
            json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
            encoding="utf-8", newline="\n")
        dest = parent / leaf
        os.replace(staging, dest)
        staging = None
        return {
            "ok": True, "path": dest.relative_to(root).as_posix(),
            "archived_at": now.isoformat(timespec="seconds"),
            "failed_checks": failed_checks,
            "failure_archive_manifest": (dest / FAILURE_RECEIPT_NAME).relative_to(root).as_posix(),
            "audit_failure": (dest / C.AUDIT_FAILURE_NAME).relative_to(root).as_posix(),
            "source_snapshot": str(snap_root),
            "snapshot_copied": False,
        }
    except Exception as exc:  # noqa: BLE001 - 留档失败不能掩盖原审计失败
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    finally:
        if staging is not None and staging.exists():
            _remove_tree_force(staging)


def _old_delivery_was_anchored(guard: "GenerationGuard | None") -> bool:
    """旧代是否由合格外部锚定为当前代（只看备份里与旧 seal 绑定的状态）。"""
    if guard is None or not getattr(guard, "backed", None):
        return False
    try:
        out_rel = guard.out.resolve().relative_to(guard.root).as_posix()
    except ValueError:
        return False
    ds_bytes = guard.backed.get(f"{out_rel}/{C.DELIVERY_STATE_NAME}")
    seal_bytes = guard.backed.get(f"{out_rel}/{C.SEAL_NAME}")
    if not ds_bytes or not seal_bytes:
        return False
    try:
        ds = json.loads(ds_bytes.decode("utf-8"))
        seal = json.loads(seal_bytes.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return False
    if not isinstance(ds, dict) or not isinstance(seal, dict):
        return False
    return bool(ds.get("anchored") is True
                and ds.get("anchor_state") == "anchored"
                and ds.get("delivery_state") == "sealed_anchored"
                and ds.get("seal_sha256") == C.sha256_bytes(seal_bytes)
                and ds.get("generation_id") == seal.get("generation_id")
                and ds.get("report_key") == seal.get("report_key"))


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
        # 生产不得用 IIA_AUDIT_INPROCESS 绕过独立子进程；测试需额外显式允许开关。
        _allow_test_inprocess = (
            os.environ.get(TEST_INPROCESS_ENV, "").strip() == "1"
            and os.environ.get("IIA_AUDIT_INPROCESS", "").strip() == "1"
        )
        _returncode = 0
        if _allow_test_inprocess:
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
            _returncode = int(proc.returncode)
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
        _issued_issues = (_validate_issued_snapshot(
            snap_root, snap_out, manifest, audit, returncode=_returncode)
            if isinstance(audit, dict) and audit.get("passed") is True else [])
        result: dict[str, Any] = {"passed": bool(isinstance(audit, dict)
                                                and audit.get("passed") is True
                                                and not _issued_issues),
                                  "audit": audit if isinstance(audit, dict) else {},
                                  "manifest": manifest, "delivery_state": "invalid",
                                  "snapshot": {"mode": "readonly-generation-copy",
                                               "frozen": True,
                                               "generation_id": manifest.get("generation_id")}}
        if _issued_issues:
            result["audit"]["passed"] = False
            result["audit"]["seal_issued"] = False
            result["audit"]["error"] = "；".join(_issued_issues[:8])
            result["audit"].setdefault("checks", []).append({
             "id": "delivery.issued", "ok": False, "issues": _issued_issues[:12]})
        if not result["passed"]:
            # v482：只对审计/签发失败留档；必须在 finally 清理只读快照前完成。
            result["failure_archive"] = _archive_failed_audit(
                root, snap_root, snap_out, manifest, result["audit"])
            return result
        result["publication"] = publish_snapshot(root, out_dir, snap_root)
        anchor_ok = False
        old_anchored = _old_delivery_was_anchored(guard)
        try:
            import anchor_manager
            anch = anchor_manager.anchor_generation(root, out_dir, guard=guard)
            result["anchor"] = anch
            result["delivery_state"] = anch.get("delivery_state", "sealed_unanchored")
            # 本机账本登记成功（ok=True）是如实完成的 unanchored 交付；只有锚流程
            # 报错（ok=False）才视为失败并回滚。但若旧代已由合格外部锚锚定，
            # 新代没有取得外部锚时不得用未锚定新代覆盖旧 current。
            anchor_ok = bool(isinstance(anch, dict) and anch.get("ok") is True)
            if anchor_ok and old_anchored and anch.get("anchored") is not True:
                anchor_ok = False
                result["anchor_downgrade"] = True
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


# v460：生产正式入口转用快照协议；兼容旧函数名（测试/直接调用都走同一实现）。
finalize_generation = finalize_generation_snapshot
_ORIGINAL_FINALIZE = finalize_generation_snapshot
