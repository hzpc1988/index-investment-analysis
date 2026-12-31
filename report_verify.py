# -*- coding: utf-8 -*-
"""v446 完整 verify_seal：哈希闭包 + 审计重放 + 当前锚状态（只读）。

verify / hygiene / reuse 共用本模块。它不签发、不改封存文件，只返回机器状态：
`delivery_state` ∈ sealed_anchored / sealed_unanchored / legacy_unsealed / invalid，
`anchor_state` ∈ anchored / unanchored / unavailable / mismatch / rollback_suspected
/ revoked / superseded。
"""
from __future__ import annotations

import json
import pathlib
import re
from typing import Any

import report_contract as C


def _embedded(html_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for role, sid in C.EMBED_SCRIPTS.items():
        m = re.search(r'<script[^>]*id=["\']' + re.escape(sid) + r'["\'][^>]*>(.*?)</script>',
                      html_text, re.S)
        if m:
            try:
                sub = json.loads(m.group(1))
                if isinstance(sub, str):
                    out[role] = C.sha256_text(sub)
            except Exception:  # noqa: BLE001
                pass
    return out


def _verify_v2(root: pathlib.Path, out: pathlib.Path, seal: dict[str, Any]) -> list[str]:
    """v445 及以前的 legacy v2 seal 校验（不签发/不升级为 v3）。"""
    errors: list[str] = []
    if seal.get("status") != "complete" or seal.get("audit_passed") is not True:
        errors.append("seal status/audit 不合法")
    rep = seal.get("report") or {}
    rp = C.safe_relpath(root, str(rep.get("path") or ""))
    if rp is None or not rp.is_file():
        errors.append("最终报告缺失或路径非法")
    else:
        raw = rp.read_bytes()
        if len(raw) != rep.get("bytes") or C.sha256_bytes(raw) != rep.get("sha256"):
            errors.append("最终报告哈希不符")
        if _embedded(raw.decode("utf-8", errors="replace")) != (seal.get("embedded") or {}):
            errors.append("内嵌子报告哈希不符")
    for a in seal.get("artifacts") or []:
        ap = C.safe_relpath(root, str(a.get("path") or ""))
        if ap is None or not ap.is_file():
            errors.append(f"附件缺失或路径非法：{a.get('path')}")
            continue
        if ap.stat().st_size != a.get("bytes") or C.sha256_file(ap) != a.get("sha256"):
            errors.append(f"附件哈希不符：{a.get('path')}")
    day = str(seal.get("report_date") or out.name)
    if not seal.get("report_date"):
        m = re.search(r"_(\d{4})-(\d{2})-(\d{2})\.html$", str((seal.get("report") or {}).get("path") or ""))
        if m:
            day = "".join(m.groups())
    bp = out / "build_info.json"
    if bp.is_file() and seal.get("build_id") != json.loads(bp.read_text(encoding="utf-8")).get("build_id"):
        errors.append("build_id 与 build_info 不一致")
    rj = root / "reports_screen" / day / "results.json"
    if rj.is_file():
        counts = json.loads(rj.read_text(encoding="utf-8")).get("counts") or {}
        if counts != seal.get("counts"):
            errors.append("counts 与 results.json 不一致")
        if int(counts.get("total", -1)) != sum(int(counts.get(k, 0)) for k in ("selected", "rejected", "unjudged")):
            errors.append("计数分区不对平")
    else:
        errors.append("results.json 缺失")
    return errors


def verify_detail(root: pathlib.Path, out: pathlib.Path, *,
                  replay_audit: bool = True, online_anchor: bool = True,
                  strict_current: bool = True,
                  anchor_cache: dict | None = None) -> dict[str, Any]:
    """完整校验入口（默认保持原语义：审计重放 + 在线锚）。

    v487 轻量验封由 ``verify_sealed_light`` 调用：不重放业务 oracle，仅验证
    封签闭包（seal/报告/附件/清单/审计报告哈希绑定）、签名与锚账本。
    """
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    base: dict[str, Any] = {
        "ok": False, "integrity_ok": False, "passed": False,
        "delivery_state": "invalid", "anchor_state": "unavailable",
        "anchored": False, "legacy": False, "errors": [], "checks": [],
    }
    seal_path = out / C.SEAL_NAME
    if not seal_path.is_file():
        base["errors"] = ["缺少 seal.json"]
        base["delivery_state"] = "legacy_unsealed" if any(out.glob("估值分布与选指报告_*.html")) else "invalid"
        return base
    try:
        seal_bytes = seal_path.read_bytes()
        seal = json.loads(seal_bytes.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        base["errors"] = [f"seal 解析失败：{type(exc).__name__}"]
        return base
    schema = seal.get("schema")
    if schema == C.SCHEMA_SEAL_LEGACY:
        errs = _verify_v2(root, out, seal)
        base.update({"legacy": True, "integrity_ok": not errs, "ok": not errs,
                     "passed": not errs, "delivery_state": "sealed_unanchored" if not errs else "invalid",
                     "anchor_state": "unanchored", "errors": errs})
        return base
    errors: list[str] = []
    if schema != C.SCHEMA_SEAL:
        errors.append("seal schema 不是当前接受的 v3")
        base["errors"] = errors
        return base
    if seal.get("status") != "complete" or seal.get("audit_passed") is not True or seal.get("hash_alg") != "sha256":
        errors.append("seal status/audit/hash_alg 不合法")
    if seal.get("bundle_root") != ".":
        errors.append("bundle_root 必须为仓库根 .")
    # 当前接受的 checker/plan 版本摘要
    _checker_drift = seal.get("checker_sha256") != C.checker_sha256(root)
    _plan_drift = seal.get("plan_sha256") != C.plan_sha256(root, version=seal.get("version"))
    if strict_current:
        if _checker_drift:
            errors.append("checker_sha256 与当前接受审计检查器不一致")
        if _plan_drift:
            errors.append("plan_sha256 与冻结统一规划不一致")
    # 附件路径/角色/哈希
    entries = seal.get("artifacts") or []
    errors.extend(C.validate_artifact_entries(root, entries))
    bad: list[str] = []
    roles: dict[str, dict[str, Any]] = {}
    for a in entries:
        if not isinstance(a, dict):
            continue
        roles[str(a.get("role"))] = a
        p = C.safe_relpath(root, str(a.get("path") or ""))
        if p is None or not p.is_file():
            bad.append(f"{a.get('path')}:missing_or_unsafe")
            continue
        try:
            if p.stat().st_size != a.get("bytes") or C.sha256_file(p) != a.get("sha256"):
                bad.append(f"{a.get('path')}:hash_mismatch")
        except OSError:
            bad.append(f"{a.get('path')}:unreadable")
    if bad:
        errors.extend(bad[:10])
    # 最终报告与内嵌
    rep = seal.get("report") or {}
    rp = C.safe_relpath(root, str(rep.get("path") or ""))
    if rp is None or not rp.is_file():
        errors.append("最终报告缺失/路径非法/链接")
    else:
        raw = rp.read_bytes()
        if len(raw) != rep.get("bytes") or C.sha256_bytes(raw) != rep.get("sha256"):
            errors.append("最终报告哈希不符")
        elif _embedded(raw.decode("utf-8", errors="replace")) != (seal.get("embedded") or {}):
            errors.append("内嵌子报告哈希不符")
    # 清单闭包：seal 中的 artifacts 必须 = manifest.artifacts + manifest 自身
    man_a = roles.get("atlas/generation_manifest.json")
    manifest: dict[str, Any] = {}
    if man_a is None:
        errors.append("seal 缺少 generation_manifest 角色")
    else:
        mp = C.safe_relpath(root, str(man_a.get("path") or ""))
        try:
            man_bytes = mp.read_bytes() if mp is not None else b""
            if C.sha256_bytes(man_bytes) != man_a.get("sha256"):
                errors.append("generation_manifest 哈希不符")
            manifest = json.loads(man_bytes.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"generation_manifest 不可读：{type(exc).__name__}")
    if manifest:
        if manifest.get("schema") != C.SCHEMA_MANIFEST:
            errors.append("generation_manifest schema 非法")
        for key in ("generation_id", "report_key", "build_id", "version", "report_date",
                    "input_snapshot_root_sha256"):
            if manifest.get(key) != seal.get(key):
                errors.append(f"manifest 与 seal 的 {key} 不一致")
        if (manifest.get("report") or {}) != (seal.get("report") or {}):
            errors.append("manifest.report 与 seal 不一致")
        if (manifest.get("embedded") or {}) != (seal.get("embedded") or {}):
            errors.append("manifest.embedded 与 seal 不一致")
        if (manifest.get("counts") or {}) != (seal.get("counts") or {}):
            errors.append("manifest.counts 与 seal 不一致")
        expected_roles = {str(a.get("role")) for a in manifest.get("artifacts") or []} | {"atlas/generation_manifest.json"}
        if set(roles) != expected_roles:
            errors.append("seal artifacts 角色集合与 manifest 闭包不一致")
        try:
            recalc = C.snapshot_root_sha256(rep, seal.get("embedded") or {}, manifest.get("artifacts") or [])
            if recalc != manifest.get("input_snapshot_root_sha256"):
                errors.append("input_snapshot_root_sha256 复算不一致")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"snapshot root 复算失败：{type(exc).__name__}")
    # 审计报告绑定
    ap = out / C.AUDIT_NAME
    if not ap.is_file():
        errors.append("缺少 audit_report.json")
    else:
        try:
            ab = ap.read_bytes()
            if C.sha256_bytes(ab) != seal.get("audit_report_sha256"):
                errors.append("audit_report 哈希与 seal 不符")
            ar = json.loads(ab.decode("utf-8"))
            if ar.get("schema") != C.SCHEMA_AUDIT or ar.get("auditor") != C.AUDITOR_ID:
                errors.append("audit_report schema/auditor 非法")
            if ar.get("passed") is not True or any(not c.get("ok") for c in ar.get("checks") or []):
                errors.append("audit_report 不是全部通过")
            if ar.get("checker_sha256") != seal.get("checker_sha256") or ar.get("plan_sha256") != seal.get("plan_sha256"):
                errors.append("audit_report checker/plan 与 seal 不一致")
            inp = ar.get("inputs") or {}
            if inp.get("generation_id") != seal.get("generation_id") or inp.get("build_id") != seal.get("build_id"):
                errors.append("audit_report inputs 与 seal 不一致")
            if man_a is not None and inp.get("manifest_sha256") != man_a.get("sha256"):
                errors.append("audit_report 未绑定当前 generation_manifest")
            if replay_audit:
                # 独立重放全部检查（不写任何文件）；伪造 seal/audit_report 无法通过。
                import report_audit
                replay_checks, _ctx = report_audit.run_checks(root, out)
                failed_replay = [c.get("id") for c in replay_checks if not c.get("ok")]
            else:
                failed_replay = []
            if failed_replay:
                # 新协议新增的强制检查项：旧版本签名报告生成时这些检查尚不存在，
                # 仅当它们（及 version.match）在重放中失败、且仓库/签章版本均为
                # 有效且不同的版本号时，才属版本漂移而非内容篡改。旧 audit 已有
                # 的检查项（raw/哈希/oracle 等）失败一律按内容问题报告。
                # 这些检查在追加新协议时不存在，或规则随后续版本升级而改变；
                # 旧版本签章报告按旧规则生成，重放差异只算版本漂移，不冒充内容篡改。
                # v482 估值暖机由"行位置+至少2个有效观测"改为"累计有效观测≥100"，
                # v482 之前的报告在全历史 oracle 与 C4/C5/清单统计上按旧规则冻结。
                _protocol_new = {"version.match", "p1a.raw_archive_manifest",
                                 "calendar.provenance", "oracle.c6_p1a_raw_bind",
                                 "oracle.history_full", "oracle.c4_c5_details",
                                 "oracle.history.PE", "oracle.history.PB",
                                 "oracle.history.PS",
                                 "oracle.number_manifest.main_stats"}
                _cur_ver = ((root / "VERSION").read_text(encoding="utf-8").strip()
                            if (root / "VERSION").is_file() else "")
                _ver_drift_ctx = (C.parse_version(_cur_ver) is not None
                                  and C.parse_version(seal.get("version")) is not None
                                  and str(seal.get("version") or "") != _cur_ver)
                _only_protocol_fail = set(failed_replay) <= ({"version.match"} | _protocol_new)
                if _ver_drift_ctx and _only_protocol_fail:
                    # 仅发布版本号前进、内容与 checker/plan 均一致：按版本漂移而非篡改处理。
                    # 旧协议报告在升级后新增的检查项不在其原 audit_report 中，同属版本漂移。
                    errors.append("seal version 重放仅版本不一致")
                else:
                    errors.append("独立审计重放失败：" + ",".join(str(x) for x in failed_replay[:8]))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"audit_report 校验异常：{type(exc).__name__}: {exc}")
    # 版本/构建/计数基本对账
    ver_path = root / "VERSION"
    _version_drift = False
    if not ver_path.is_file():
        if strict_current:
            # v470 B1：缺 VERSION 必须直接失败，且该错误不归入“仅版本漂移”前缀。
            errors.append("仓库缺少 VERSION 文件，无法核对 seal 版本")
        else:
            _version_drift = str(seal.get("version") or "") != ""
    else:
        _disk_ver = ver_path.read_text(encoding="utf-8").strip()
        if C.parse_version(_disk_ver) is None or C.parse_version(seal.get("version")) is None:
            if strict_current:
                errors.append("仓库 VERSION 或 seal.version 非法，无法核对版本")
            else:
                _version_drift = True
        elif seal.get("version") != _disk_ver:
            if strict_current:
                errors.append("seal version 与仓库 VERSION 不一致")
            else:
                _version_drift = True
    bp = out / "build_info.json"
    if bp.is_file() and seal.get("build_id") != json.loads(bp.read_text(encoding="utf-8")).get("build_id"):
        errors.append("build_id 与 build_info 不一致")
    day = str(seal.get("report_date") or out.name)
    if not seal.get("report_date"):
        m = re.search(r"_(\d{4})-(\d{2})-(\d{2})\.html$", str((seal.get("report") or {}).get("path") or ""))
        if m:
            day = "".join(m.groups())
    if replay_audit or strict_current:
        rj = root / "reports_screen" / day / "results.json"
        if rj.is_file():
            counts = json.loads(rj.read_text(encoding="utf-8")).get("counts") or {}
            if counts != seal.get("counts"):
                errors.append("counts 与 results.json 不一致")
            if int(counts.get("total", -1)) != sum(int(counts.get(k, 0)) for k in ("selected", "rejected", "unjudged")):
                errors.append("计数分区不对平")
        else:
            errors.append("results.json 缺失")
    integrity_ok = not errors
    _version_prefixes = ("checker_sha256", "plan_sha256", "seal version")
    if strict_current:
        _version_drift_only = bool(errors) and all(
            str(e).startswith(_version_prefixes) for e in errors)
    else:
        _version_drift_only = bool(_checker_drift or _plan_drift or _version_drift) and not errors
    anchor: dict[str, Any] = {"anchor_state": "unavailable", "anchored": False}
    try:
        import anchor_manager
        anchor = anchor_manager.verify_current(
            root, out, seal, online=online_anchor, anchor_cache=anchor_cache)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"锚状态校验异常：{type(exc).__name__}: {exc}")
        anchor = {"ok": False, "anchor_state": "unavailable", "anchored": False, "delivery_state": "invalid"}
    anchor_state = str(anchor.get("anchor_state") or "unavailable")
    bad_anchor_states = {"mismatch", "rollback_suspected", "revoked", "superseded"}
    anchor_ok = bool(anchor.get("ok")) and anchor_state not in bad_anchor_states
    if anchor_state in bad_anchor_states:
        errors.extend(str(e) for e in (anchor.get("errors") or [anchor_state]))
    if integrity_ok and anchor.get("anchored") is True and anchor_ok:
        delivery_state = "sealed_anchored"
        ok = True
    elif integrity_ok and anchor_state == "unanchored" and anchor_ok:
        delivery_state = "sealed_unanchored"
        ok = True
    elif integrity_ok and anchor_state == "unavailable":
        # 本地自洽但锚不可用：允许可读为 sealed_unanchored，但 verify/清理不得当作已锚定。
        delivery_state = "sealed_unanchored"
        ok = False
        if not anchor.get("errors"):
            errors.append("锚不可用：只能 sealed_unanchored，禁止清理/称已锚定")
    else:
        delivery_state = "invalid"
        ok = False
    base.update({
        "ok": bool(ok and integrity_ok), "integrity_ok": integrity_ok,
        "passed": bool(ok and integrity_ok), "delivery_state": delivery_state,
        "anchor_state": anchor_state, "anchored": bool(anchor.get("anchored")),
        "anchor": anchor, "legacy": False, "errors": errors,
        "checks": (replay_checks if "replay_checks" in locals() else []),
        "version_drift_only": bool(_version_drift_only),
        "content_integrity_ok": (integrity_ok if not strict_current else not any(
            not str(e).startswith(_version_prefixes) for e in errors if e != "锚状态校验异常")),
        "seal_sha256": C.sha256_bytes(seal_bytes),
    })
    return base


def verify_sealed_light(root: pathlib.Path, out: pathlib.Path, *,
                        online_anchor: bool = False,
                        anchor_cache: dict | None = None) -> dict[str, Any]:
    """v487 轻量验封：封签闭包 + 离线签名/锚账本；不重放 73 项业务审计。

    旧 checker/plan/版本号漂移记录为 ``version_drift_only``，不作为篡改或清理
    阻断；封签、哈希、审计报告绑定、签名账本/当前代回放任一失败仍然 fail-closed。
    """
    return verify_detail(root, out, replay_audit=False, online_anchor=online_anchor,
                         strict_current=False, anchor_cache=anchor_cache)


def verify_seal(root: pathlib.Path, out: pathlib.Path, *, day: str | None = None) -> tuple[bool, list[str]]:
    detail = verify_detail(root, out)
    return bool(detail.get("ok")), list(detail.get("errors") or [])


def verify_single_report(root: pathlib.Path, out: pathlib.Path) -> dict[str, Any]:
    """v466 单指数交付 profile 专用 verify（不读 atlas 专用常量/不改变 verify_detail）。"""
    import single_delivery
    return single_delivery.verify_single_report(root, out)


def verify_single_report_light(root: pathlib.Path, out_dir: pathlib.Path, *,
                               online_anchor: bool = False,
                               anchor_cache: dict | None = None) -> dict[str, Any]:
    """v487 单指数报告轻量验封：哈希闭包/审计绑定/离线锚；不重放 single oracle。

    不修改 single_delivery.py（其属 SINGLE_CHECKER_FILES）；仅复用其路径/工件
    结构辅助函数，并保持与完整 verify 相同的封签闭包检查强度。
    """
    import single_delivery as sd
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    base: dict[str, Any] = {
        "ok": False, "integrity_ok": False, "passed": False, "profile": C.SINGLE_PROFILE,
        "delivery_state": "invalid", "anchor_state": "unavailable", "anchored": False,
        "legacy": False, "errors": [], "checks": [], "version_drift_only": False,
        "content_integrity_ok": False,
    }
    coords = sd._coords_from_out(root, out)
    if coords is None:
        base["errors"] = ["out_dir 不在受管单指数路径 reports_single/<area>/<code>/<day>/"]
        return base
    area, code, day = coords
    rk = sd._report_key(area, code, day)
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
    _checker_drift = seal.get("checker_sha256") != C.single_checker_sha256(root)
    _plan_drift = seal.get("plan_sha256") != C.plan_sha256(root, version=seal.get("version"))
    if not isinstance(seal.get("build_id"), str) or not seal.get("build_id"):
        errors.append("seal.build_id 缺失")
    if seal.get("counts") is not None:
        errors.append("单指数 seal.counts 应为 null")
    entries = seal.get("artifacts") if isinstance(seal.get("artifacts"), list) else []
    rep = seal.get("report") if isinstance(seal.get("report"), dict) else {}
    report_rel = str(rep.get("path") or "")
    art_errors = sd._validate_single_artifact_entries(
        root, area, code, day, report_rel, entries, include_manifest_role=True)
    if art_errors:
        errors.extend(art_errors[:20])
    roles: dict[str, dict[str, Any]] = {}
    for a in entries:
        if not isinstance(a, dict):
            continue
        role = str(a.get("role"))
        roles[role] = a
        p = C.safe_relpath(root, str(a.get("path") or ""))
        if p is None or not p.is_file():
            errors.append(f"{a.get('path')}:missing_or_unsafe")
            continue
        try:
            if p.stat().st_size != a.get("bytes") or C.sha256_file(p) != a.get("sha256"):
                errors.append(f"{a.get('path')}:hash_mismatch")
        except OSError:
            errors.append(f"{a.get('path')}:unreadable")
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
            if ar.get("schema") != C.SCHEMA_AUDIT or ar.get("auditor") != sd.SINGLE_AUDITOR_ID:
                errors.append("audit_report schema/auditor 非法")
            if ar.get("audit_version") != sd.SINGLE_AUDIT_VERSION:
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
        except Exception as exc:  # noqa: BLE001
            errors.append(f"audit_report 校验异常：{type(exc).__name__}: {exc}")
    ver_path = root / "VERSION"
    _version_drift = False
    if ver_path.is_file() and seal.get("version") != ver_path.read_text(encoding="utf-8").strip():
        _version_drift = True
    ds_path = out / C.DELIVERY_STATE_NAME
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
    integrity_ok = not errors
    try:
        import anchor_manager
        anchor = anchor_manager.verify_current(
            root, out, seal, online=online_anchor, anchor_cache=anchor_cache)
    except Exception as exc:  # noqa: BLE001
        anchor = {"ok": False, "anchor_state": "unavailable", "anchored": False,
                  "delivery_state": "invalid", "errors": [str(exc)]}
    anchor_state = str(anchor.get("anchor_state") or "unavailable")
    bad_anchor_states = {"mismatch", "rollback_suspected", "revoked", "superseded"}
    anchor_ok = bool(anchor.get("ok")) and anchor_state not in bad_anchor_states
    all_errors = list(errors)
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
    _version_drift_only = bool(_checker_drift or _plan_drift or _version_drift) and integrity_ok
    base.update({
        "ok": bool(ok and integrity_ok), "integrity_ok": bool(integrity_ok),
        "passed": bool(ok and integrity_ok), "delivery_state": delivery_state,
        "anchor_state": anchor_state, "anchored": bool(anchor.get("anchored")),
        "anchor": anchor, "legacy": False, "errors": all_errors, "checks": [],
        "version_drift_only": bool(_version_drift_only),
        "content_integrity_ok": bool(integrity_ok),
        "seal_sha256": C.sha256_bytes(seal_bytes),
    })
    return base
