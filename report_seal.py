# -*- coding: utf-8 -*-
"""最终报告的**生产器侧**关键值账本与兼容入口（v446 起不再签发 seal）。

* `build_key_values`：构建 P0 行级关键值摘要（展示值摘要，不冒充全量血缘）。
* `write_seal`：仅兼容旧调用；实际委托生产器冻结清单 + 独立审计器 `report_audit`
  完成全部检查并签发。生产器自身不再写 `seal.json`。
* `verify_seal`：委托独立只读 `report_verify.verify_detail`（含哈希闭包、审计重放、
  锚当前状态）。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any

import report_contract as C

SCHEMA = C.SCHEMA_SEAL
SEAL_NAME = C.SEAL_NAME
KEY_VALUES_NAME = C.KEY_VALUES_NAME


def sha256_file(path: pathlib.Path) -> str:
    return C.sha256_file(path)


def _sha_text(text: str) -> str:
    return C.sha256_text(text)


def _embedded(html_text: str) -> tuple[dict[str, str], list[str]]:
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
            result[role] = _sha_text(sub)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"内嵌文档 {script_id} 解析失败：{type(exc).__name__}")
    return result, errors


def _relpath(p: pathlib.Path, root: pathlib.Path) -> str:
    return p.resolve().relative_to(root.resolve()).as_posix()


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
    """P0 最小关键值账本：计数、地区、入选 ETF 规模与未证实最大标记。"""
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
            "list_confirmed": bool((r.get("etf_decision") or {}).get("list_confirmed", True)),
            "etfs": [{k: x.get(k) for k in (
                "code", "size", "size_exact_yi", "size_yuan", "oracle_size_yuan",
                "shares_raw_value", "nav",
                "data_fresh", "fresh_reason", "trade_date", "nav_date", "shares_date",
                "tier", "verification_state", "verification_reason", "verification_label",
                "pruned", "not_evaluated", "prune_basis",
                "fee", "fee_complete", "fee_missing_components",
                "premium_pct", "premium_basis", "amount_avg_20d")}
                for x in (r.get("etfs") or [])],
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
        "note": "P0 行级决策摘要账本；完整独立 oracle 证据见 oracle_inputs 与审计报告覆盖率。",
    }
    dst = out_dir / KEY_VALUES_NAME
    if dst.exists():
        C.set_readonly(dst, False)
    dst.write_text(json.dumps(kv, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return dst


def write_seal(root: pathlib.Path, out_dir: pathlib.Path) -> pathlib.Path:
    """兼容入口：生产器不再自签；冻结清单后由独立审计器签发。"""
    import report_delivery
    import report_audit
    root, out_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve()
    report_delivery.build_manifest(root, out_dir)
    rep = report_audit.audit(root, out_dir)
    if not rep.get("passed"):
        raise RuntimeError("独立审计未通过，未签发 seal：" + "；".join(
            str(c.get("id")) for c in rep.get("checks", []) if not c.get("ok")))
    return out_dir / SEAL_NAME


def verify_seal(root: pathlib.Path, out_dir: pathlib.Path, *,
                day: str | None = None) -> tuple[bool, list[str]]:
    import report_verify
    return report_verify.verify_seal(root, out_dir, day=day)
