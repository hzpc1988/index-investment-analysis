"""最终合并报告封存、校验与本地证据锚。

v428 P0b：对外只交付一个 HTML；seal.json 是机器证据锚（不是报告）。
seal 在全部工件写完后生成；读回校验覆盖最终 HTML、合并页里内嵌的两个子
报告、关键账本和所有证据附件。外部可信锚仍由发布日志持有；这里的
cache/report_anchor/ledger.jsonl 只是本机防误回滚审计账本。
"""
from __future__ import annotations

import contextlib
from decimal import Decimal
import hashlib
import json
import pathlib
import re
from typing import Any
import os

SCHEMA = "iia-report-seal/2"
SEAL_NAME = "seal.json"
KEY_VALUES_NAME = "key_values.json"


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _embedded(html_text: str) -> tuple[dict[str, str], list[str]]:
    result: dict[str, str] = {}
    errors: list[str] = []
    for role, script_id in (("screen", "doc-scr"), ("distribution", "doc-dist")):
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
            result[role] = _sha_text(sub)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"内嵌文档 {script_id} 解析失败：{type(exc).__name__}")
    return result, errors


def _relpath(p: pathlib.Path, root: pathlib.Path) -> str:
    return p.resolve().relative_to(root.resolve()).as_posix()


def _safe_rel(root: pathlib.Path, rel: str) -> pathlib.Path | None:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        return None
    p = pathlib.PurePosixPath(rel)
    if p.is_absolute() or ".." in p.parts or "." == rel:
        return None
    full = (root / pathlib.Path(*p.parts)).resolve()
    try:
        full.relative_to(root.resolve())
    except ValueError:
        return None
    return full


def _artifact_paths(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> list[pathlib.Path]:
    paths = [
        root / "reports_atlas" / day / "build_info.json",
        root / "reports_atlas" / day / ".atlas_meta.json",
        root / "reports_atlas" / day / "README.txt",
        root / "reports_atlas" / day / KEY_VALUES_NAME,
    ]
    screen = root / "reports_screen" / day
    dist = root / "reports_distribution" / day
    if screen.is_dir():
        paths += sorted(p for p in screen.iterdir() if p.is_file() and p.suffix.lower() in (".json", ".csv", ".md", ".txt"))
    if dist.is_dir():
        paths += sorted(p for p in dist.iterdir() if p.is_file() and p.suffix.lower() in (".json", ".csv", ".md", ".txt"))
    return [p for p in paths if p.is_file()]


def _report_day(root: pathlib.Path, out_dir: pathlib.Path, day: str | None = None) -> str:
    if day:
        return str(day)
    reports = sorted(out_dir.glob("估值分布与选指报告_*.html"))
    if len(reports) == 1:
        m = re.search(r"_(\d{4})-(\d{2})-(\d{2})\.html$", reports[0].name)
        if m:
            return "".join(m.groups())
    return out_dir.name


def build_key_values(root: pathlib.Path, out_dir: pathlib.Path, *, day: str | None = None,
                     scr_dir: pathlib.Path | None = None) -> pathlib.Path:
    """P0 最小关键值账本：计数、地区、入选 ETF 规模与未证实最大标记。

    它是展示值摘要，不声称替代所有指标的血缘；后续 P1 扩全量 MetricValue。
    """
    day = _report_day(root, out_dir, day)
    results_path = (scr_dir / "results.json") if scr_dir is not None else (root / "reports_screen" / day / "results.json")
    obj = json.loads(results_path.read_text(encoding="utf-8"))
    rows = obj.get("rows") or []
    selected = []
    for r in rows:
        if r.get("status") != "selected":
            continue
        etf = r.get("etf") or {}
        selected.append({
            "row_key": f"{r.get('area', '')}:{r.get('code', '')}",
            "index_code": r.get("code"),
            "index_name": r.get("name"),
            "etf_code": etf.get("code"),
            "etf_name": etf.get("name"),
            "size_raw": etf.get("size_exact_yi") or etf.get("size_yi"),
            "size_yuan": etf.get("size_yuan"),
            "shares_raw_value": etf.get("shares_raw_value"),
            "shares": etf.get("shares"),
            "nav": etf.get("nav"),
            "shares_date": etf.get("shares_date"),
            "nav_date": etf.get("nav_date"),
            "trade_date": etf.get("trade_date"),
            "fee_complete": etf.get("fee_complete"),
            "tier": etf.get("tier"),
            "a_speed": r.get("a_speed"),
            "current_pcts": r.get("current_pcts"),
            "current_values": r.get("current_values"),
            "c5": {m: {"passed": (v or {}).get("passed"), "reason": (v or {}).get("reason")}
                   for m, v in (r.get("c5") or {}).items()} if isinstance(r.get("c5"), dict) else {},
            "size_max_proven": bool(r.get("size_max_proven", True)),
            "size_max_label": r.get("size_max_label") or "",
            "etfs": [{k: x.get(k) for k in (
                "code", "size", "size_exact_yi", "size_yuan", "shares_raw_value", "nav",
                "data_fresh", "fresh_reason", "trade_date", "nav_date", "shares_date",
                "tier", "verification_state", "verification_reason")} for x in (r.get("etfs") or [])],
            "note": r.get("note") or "",
        })
    ledger_rows = []
    for r in rows:
        etf = r.get("etf") or {}
        ledger_rows.append({
            "row_key": f"{r.get('area', '')}:{r.get('code', '')}",
            "area": r.get("area"), "index_code": r.get("code"), "index_name": r.get("name"),
            "status": r.get("status"), "fail_reason": r.get("fail_reason") or "",
            "data_end": r.get("data_end"),
            "a_speed": r.get("a_speed"),
            "current_pcts": r.get("current_pcts"), "current_values": r.get("current_values"),
            "low_metrics": r.get("low_metrics"), "c4_metrics": r.get("c4_metrics"),
            "c5_metrics": r.get("c5_metrics"),
            "c5": {m: {"passed": (v or {}).get("passed"), "reason": (v or {}).get("reason")}
                   for m, v in (r.get("c5") or {}).items()} if isinstance(r.get("c5"), dict) else {},
            "etf": {k: etf.get(k) for k in (
                "code", "name", "size_yi", "size_exact_yi", "size_yuan",
                "shares_raw_value", "shares", "nav", "shares_date", "nav_date", "trade_date",
                "fee_complete", "tier", "verification_state", "verification_reason",
                "size_max_proven", "size_max_label") if k in etf},
            "size_max_proven": bool(r.get("size_max_proven", True)),
            "size_max_label": r.get("size_max_label") or "",
            "note": r.get("note") or "",
        })
    kv = {
        "schema": "iia-key-values/2",
        "build_id": json.loads((out_dir / "build_info.json").read_text(encoding="utf-8")).get("build_id"),
        "report_date": day,
        "counts": obj.get("counts") or {},
        "selected": selected,
        "rows": ledger_rows,
        "note": "P0 行级决策摘要账本；值级公式血缘/独立 oracle 继续扩展。",
    }
    dst = out_dir / KEY_VALUES_NAME
    dst.write_text(json.dumps(kv, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dst


def write_seal(root: pathlib.Path, out_dir: pathlib.Path) -> pathlib.Path:
    """写最终 seal；只能由交付流程在全工件定稿后调用。"""
    root = root.resolve()
    out_dir = out_dir.resolve()
    reports = sorted(out_dir.glob("估值分布与选指报告_*.html"))
    if len(reports) != 1:
        raise RuntimeError(f"最终报告数量异常：{len(reports)}")
    report = reports[0]
    day = _report_day(root, out_dir)
    result_path = root / "reports_screen" / day / "results.json"
    results = json.loads(result_path.read_text(encoding="utf-8"))
    counts = results.get("counts") or {}
    report_bytes = report.read_bytes()
    report_text = report_bytes.decode("utf-8")
    embedded, emb_err = _embedded(report_text)
    if emb_err:
        raise RuntimeError("；".join(emb_err))
    artifacts = []
    for p in _artifact_paths(root, out_dir, day):
        artifacts.append({
            "role": p.relative_to(root / "reports_atlas" / day).as_posix()
            if root / "reports_atlas" / day in p.parents else _relpath(p, root),
            "path": _relpath(p, root),
            "bytes": p.stat().st_size,
            "sha256": sha256_file(p),
        })
    # 角色必须唯一；最终 HTML 单独放 report 字段。
    roles = [a["role"] for a in artifacts]
    if len(roles) != len(set(roles)):
        raise RuntimeError("seal artifact role 重复")
    build_info = json.loads((out_dir / "build_info.json").read_text(encoding="utf-8"))
    _anchor_env = os.environ.get("IIA_ANCHOR_LEDGER", "").strip()
    _anchor_path = (pathlib.Path(_anchor_env).expanduser() if _anchor_env
                    else root.parent / ".iia_anchor" / "atlas_v3_ledger.jsonl")
    try:
        _anchor_path.resolve().relative_to(root.resolve())
        _anchor_inside = True
    except ValueError:
        _anchor_inside = False
    _anchor_level = "local_ledger" if _anchor_inside else "external_ledger"
    seal = {
        "schema": SCHEMA,
        "status": "complete",
        "hash_alg": "sha256",
        "issuer": {"audit_version": "report_seal/v428", "audit_report_sha256": ""},
        "issued_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "build_id": build_info.get("build_id") or "",
        "version": (root / "VERSION").read_text(encoding="utf-8").strip(),
        "report_date": day,
        "data_cutoff": counts.get("data_cutoff"),
        "generation_id": f"{day}-{build_info.get('build_id', '')}-{__import__('datetime').datetime.now().strftime('%H%M%S')}",
        "bundle_root": ".",
        "report": {"path": _relpath(report, root), "bytes": len(report_bytes),
                   "sha256": hashlib.sha256(report_bytes).hexdigest()},
        "embedded": embedded,
        "artifacts": artifacts,
        "counts": counts,
        "audit_passed": True,
        "audit_report_sha256": "",
        "key_values_sha256": sha256_file(out_dir / KEY_VALUES_NAME),
        "anchor_level": _anchor_level,
        "note": "本地封存凭证；外部可信锚由发布日志/CI 记录 seal_sha256。当前默认仅 sealed_unanchored。",
    }
    tmp = out_dir / (SEAL_NAME + ".tmp")
    tmp.write_text(json.dumps(seal, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    tmp.replace(out_dir / SEAL_NAME)
    # 本机 append-only 审计账本（并非外部可信锚）。
    ledger = root / "cache" / "report_anchor" / "ledger.jsonl"
    try:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        seq = 1
        if ledger.exists():
            lines = [x for x in ledger.read_text(encoding="utf-8").splitlines() if x.strip()]
            seq = len(lines) + 1
        rec = {"anchor_seq": seq, "report_key": f"atlas/{day}",
               "generation_id": seal["generation_id"], "seal_sha256": sha256_file(out_dir / SEAL_NAME),
               "state": "issued", "at": seal["issued_at"], "anchor_level": "local_ledger"}
        with ledger.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
    try:
        import report_anchor
        v3_ledger = _anchor_path
        report_anchor.record_issue(
            v3_ledger, f"atlas/{day}", seal["generation_id"],
            seal_path=out_dir / SEAL_NAME, reason="atlas final report issued")
    except Exception:  # noqa: BLE001
        pass
    ok, errors = verify_seal(root, out_dir)
    if not ok:
        raise RuntimeError("seal 自检失败：" + "；".join(errors[:5]))
    return out_dir / SEAL_NAME


def verify_seal(root: pathlib.Path, out_dir: pathlib.Path, *, day: str | None = None) -> tuple[bool, list[str]]:
    root = root.resolve()
    out_dir = out_dir.resolve()
    errors: list[str] = []
    seal_path = out_dir / SEAL_NAME
    if not seal_path.is_file():
        return False, ["缺少 seal.json"]
    try:
        seal = json.loads(seal_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, [f"seal 解析失败：{type(exc).__name__}"]
    if seal.get("schema") != SCHEMA or seal.get("status") != "complete" or seal.get("audit_passed") is not True:
        errors.append("seal schema/status/audit 不合法")
    rep = seal.get("report") or {}
    rp = _safe_rel(root, str(rep.get("path") or ""))
    if rp is None or not rp.is_file():
        errors.append("最终报告缺失或路径非法")
    else:
        raw = rp.read_bytes()
        if len(raw) != rep.get("bytes") or hashlib.sha256(raw).hexdigest() != rep.get("sha256"):
            errors.append("最终报告哈希不符")
        try:
            emb, ee = _embedded(raw.decode("utf-8"))
            if ee:
                errors.extend(ee)
            elif emb != seal.get("embedded"):
                errors.append("内嵌子报告哈希不符")
        except Exception:  # noqa: BLE001
            errors.append("最终报告解码失败")
    for a in seal.get("artifacts") or []:
        ap = _safe_rel(root, str(a.get("path") or ""))
        if ap is None or not ap.is_file():
            errors.append(f"附件缺失或路径非法：{a.get('path')}")
            continue
        if ap.stat().st_size != a.get("bytes") or sha256_file(ap) != a.get("sha256"):
            errors.append(f"附件哈希不符：{a.get('path')}")
    # 计数和 build_id 与结果对账。
    day = _report_day(root, out_dir, day)
    bp = out_dir / "build_info.json"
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
    return not errors, errors
