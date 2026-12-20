"""独立只读交付审计（v430）。

不 import 生产计算/渲染模块；只用标准库从磁盘字节重算哈希、解析合并页内嵌的
两份子报告、核对计数/CSV 行数，并写出 audit_report.json。它不是外部签名锚，
只把“生产器自检”变成可由独立进程复核的证据。
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import sys
import csv
from decimal import Decimal, InvalidOperation
import os


def h(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def audit(root: pathlib.Path, out: pathlib.Path) -> dict:
    root, out = root.resolve(), out.resolve()
    day = out.name
    checks: list[dict] = []
    seal_path = out / "seal.json"
    seal = json.loads(seal_path.read_text(encoding="utf-8")) if seal_path.is_file() else {}
    checks.append({"id": "seal.schema", "ok": seal.get("schema") == "iia-report-seal/2"
                   and seal.get("status") == "complete"})
    ver_path = root / "VERSION"
    ver_ok = (not ver_path.is_file()) or (seal.get("version") == ver_path.read_text(encoding="utf-8").strip())
    checks.append({"id": "version.match", "ok": ver_ok})
    rp = out / str((seal.get("report") or {}).get("path", "")).split("/")[-1]
    raw = rp.read_bytes() if rp.is_file() else b""
    checks.append({"id": "report.hash", "ok": bool(raw) and hashlib.sha256(raw).hexdigest()
                   == (seal.get("report") or {}).get("sha256")})
    emb = {}
    sub_texts = {}
    text = raw.decode("utf-8", errors="replace")
    for role, sid in (("screen", "doc-scr"), ("distribution", "doc-dist")):
        m = re.search(r'<script[^>]*id=["\']' + sid + r'["\'][^>]*>(.*?)</script>', text, re.S)
        if m:
            try:
                sub_texts[role] = json.loads(m.group(1))
                emb[role] = hashlib.sha256(sub_texts[role].encode("utf-8")).hexdigest()
            except Exception:  # noqa: BLE001
                emb[role] = None
    checks.append({"id": "embedded.hash", "ok": bool(emb) and emb == seal.get("embedded")})
    bad = []
    for a in seal.get("artifacts") or []:
        p = (root / a.get("path", "")).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            bad.append(a.get("path")); continue
        if not p.is_file() or p.stat().st_size != a.get("bytes") or h(p) != a.get("sha256"):
            bad.append(a.get("path"))
    checks.append({"id": "artifacts.hash", "ok": not bad, "bad": bad[:10]})
    res_path = root / "reports_screen" / day / "results.json"
    counts = json.loads(res_path.read_text(encoding="utf-8")).get("counts", {}) if res_path.is_file() else {}
    total = sum(int(counts.get(k, 0)) for k in ("selected", "rejected", "unjudged"))
    checks.append({"id": "counts.partition", "ok": bool(counts) and total == int(counts.get("total", -1))
                   and counts == seal.get("counts")})
    try:
        import claims
        got_claims = claims.extract_html_claims(sub_texts.get("screen", ""))
        claim_ok = all(str(got_claims.get(f"counts.{k}")) == str(counts.get(k))
                       for k in ("total", "selected", "rejected", "unjudged"))
        checks.append({"id": "claims.html", "ok": claim_ok})
    except Exception as exc:  # noqa: BLE001
        checks.append({"id": "claims.html", "ok": False, "error": type(exc).__name__})
    # CSV 行数（不含表头）与结果状态数核对；缺文件视为不通过。
    csv_dir = root / "reports_screen" / day
    bad_csv = []
    for name, key in (("selected.csv", "selected"), ("rejected.csv", "rejected"), ("unjudged.csv", "unjudged")):
        p = csv_dir / name
        if not p.is_file():
            bad_csv.append(name + ":missing"); continue
        with p.open(encoding="utf-8", errors="replace", newline="") as _f:
            n = max(0, sum(1 for _ in csv.reader(_f)) - 1)
        if n != int(counts.get(key, 0)):
            bad_csv.append(f"{name}:{n}!={counts.get(key, 0)}")
    checks.append({"id": "csv.counts", "ok": not bad_csv, "bad": bad_csv})
    kv_path = out / "key_values.json"
    kv_ok = False
    kv_bad: list[str] = []
    if kv_path.is_file():
        kv = json.loads(kv_path.read_text(encoding="utf-8"))
        kv_ok = (kv.get("counts") == counts and seal.get("key_values_sha256") == h(kv_path))
        rows = kv.get("rows") or []
        if len(rows) != int(counts.get("total", -1)):
            kv_ok = False; kv_bad.append("rows total mismatch")
        if len({x.get("row_key") for x in rows}) != len(rows):
            kv_ok = False; kv_bad.append("duplicate row_key")
        for st in ("selected", "rejected", "unjudged"):
            if sum(1 for x in rows if x.get("status") == st) != int(counts.get(st, 0)):
                kv_ok = False; kv_bad.append(f"rows status {st} mismatch")
        sel = kv.get("selected") or []
        if len(sel) != int(counts.get("selected", 0)):
            kv_ok = False; kv_bad.append("selected ledger count mismatch")
        for row in sel:
            key = row.get("index_code")
            try:
                sy = Decimal(str(row.get("shares_raw_value"))) * Decimal("10000") * Decimal(str(row.get("nav")))
                if row.get("size_yuan") is None or Decimal(str(row["size_yuan"])) != sy:
                    kv_bad.append(f"{key}: size formula mismatch")
                if not sy > Decimal("200000000"):
                    kv_bad.append(f"{key}: selected but size <= 2亿")
            except (InvalidOperation, TypeError, ValueError):
                kv_bad.append(f"{key}: invalid size inputs")
            if row.get("a_speed") is None:
                kv_bad.append(f"{key}: missing a_speed")
            if not row.get("current_pcts") or any(row["current_pcts"].get(m) is None for m in ("PE", "PB", "PS")):
                kv_bad.append(f"{key}: missing current_pcts")
            if any((v or {}).get("passed") is not True for v in (row.get("c5") or {}).values()):
                kv_bad.append(f"{key}: selected C5 not all passed")
            cand = row.get("etfs") or []
            if cand:
                try:
                    def _sz(x):
                        if x.get("size_yuan") is not None:
                            return Decimal(str(x["size_yuan"])) / Decimal("100000000")
                        if x.get("size_exact_yi") is not None:
                            return Decimal(str(x["size_exact_yi"]))
                        return Decimal(str(x["size"])) if x.get("size") is not None else None
                    q = [x for x in cand if x.get("verification_state") == "qualified"]
                    u = [x for x in cand if x.get("verification_state") == "unknown"]
                    if q:
                        best = sorted(q, key=lambda x: (-(_sz(x) or Decimal("-1")), str(x.get("code") or "")))[0]
                        if str(best.get("code")) != str(row.get("etf_code")):
                            kv_bad.append(f"{key}: selected not max qualified")
                        bsz = _sz(best)
                        threats = [x for x in u if _sz(x) is None or _sz(x) > bsz
                                   or (_sz(x) == bsz and str(x.get("code") or "") < str(best.get("code") or ""))]
                        expected = not threats
                        if bool(row.get("size_max_proven")) != expected:
                            kv_bad.append(f"{key}: size_max_proven mismatch")
                except (InvalidOperation, TypeError, ValueError):
                    kv_bad.append(f"{key}: candidate size invalid")
        kv_ok = kv_ok and not kv_bad
    checks.append({"id": "key_values.selected_recompute", "ok": kv_ok, "bad": kv_bad[:10]})
    # 本机 append-only 审计账本：只证明防误回滚，不等于外部可信锚。
    ledger_rec = None
    ledger = root / "cache" / "report_anchor" / "ledger.jsonl"
    if ledger.is_file():
        try:
            for line in ledger.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                rec = json.loads(line)
                if rec.get("report_key") == f"atlas/{day}":
                    ledger_rec = rec
        except Exception:  # noqa: BLE001
            ledger_rec = None
    checks.append({"id": "anchor.local_ledger", "ok": bool(
        ledger_rec and seal_path.is_file() and ledger_rec.get("seal_sha256") == h(seal_path)
        and ledger_rec.get("state") == "issued"),
        "anchor_level": "local_ledger"})
    try:
        import report_anchor
        _anchor_env = os.environ.get("IIA_ANCHOR_LEDGER", "").strip()
        _v3_path = (pathlib.Path(_anchor_env).expanduser() if _anchor_env
                    else root / "cache" / "report_anchor" / "v3_ledger.jsonl")
        _rec = report_anchor.current(f"atlas/{day}", _v3_path)
        _vr = report_anchor.verify_record(_rec, seal_path, _v3_path) if _rec else {"ok": False}
        checks.append({"id": "anchor.v3_protocol", "ok": bool(_vr.get("ok")),
                       "anchor_state": "anchored" if _anchor_env and _vr.get("ok") else _vr.get("anchor_state"),
                       "anchor_level": "external_ledger" if _anchor_env else "local_ledger"})
    except Exception as exc:  # noqa: BLE001
        checks.append({"id": "anchor.v3_protocol", "ok": False, "error": type(exc).__name__})
    passed = all(c.get("ok") for c in checks)
    report = {
        "schema": "iia-audit-report/1", "auditor": "report_audit/v430-independent-readonly",
        "checker_sha256": h(pathlib.Path(__file__).resolve()), "generated_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
        "seal_sha256": h(seal_path) if seal_path.is_file() else "",
        "counts": counts, "checks": checks, "passed": passed,
        "anchor_state": "local_ledger_only_unanchored",
        "limitation": "独立哈希/计数复核；尚未覆盖原始数据独立重算、C5/分位/XIRR oracle 与外部可信锚。",
    }
    (out / "audit_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    root = pathlib.Path(argv[0]) if len(argv) > 0 else pathlib.Path(__file__).resolve().parent
    out = pathlib.Path(argv[1]) if len(argv) > 1 else root / "reports_atlas" / __import__("datetime").date.today().strftime("%Y%m%d")
    rep = audit(root, out)
    print(json.dumps({"passed": rep["passed"], "checks": [c["id"] for c in rep["checks"] if not c.get("ok")]}, ensure_ascii=False))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
