# -*- coding: utf-8 -*-
"""v451 交付协议故障注入矩阵（可独立运行）。

逐项验证：干净包通过；篡改 HTML/CSV/账本/清单/审计报告/检查器/规划/构建号
全部失败；路径逃逸/symlink junction/重复 role 被拒；审计失败不写 seal；
锚缺失/篡改/撤销/回滚按状态机拒绝；空响应与失败不写有效缓存；跨日 hygiene
不会把无效组当完整组。运行：python report_fault_matrix.py [out.json]
"""
from __future__ import annotations

import contextlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable

ROOT = pathlib.Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import report_contract as C  # noqa: E402
import report_delivery  # noqa: E402
import report_verify  # noqa: E402
import source_rules  # noqa: E402
from stats import delivery_fixture as FX  # noqa: E402


def _fresh(base: pathlib.Path, name: str, **kw: Any) -> dict[str, Any]:
    d = base / name
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    return FX.build_repo(d / "repo", **kw)


def _unlock_write(path: pathlib.Path, text: str, mode: str = "a") -> None:
    C.set_readonly(path, False)
    if mode == "a":
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")
    else:
        path.write_text(text, encoding="utf-8")


def _expect_invalid(fx: dict[str, Any], *needles: str) -> tuple[bool, str]:
    detail = report_verify.verify_detail(fx["root"], fx["out"])
    ok = (not detail["integrity_ok"]) or (not detail["ok"])
    errors = " | ".join(str(e) for e in detail.get("errors") or [])
    if needles and not any(n in errors for n in needles):
        ok = False
    return ok, errors[:300]


def run_matrix(base: pathlib.Path | None = None) -> list[dict[str, Any]]:
    own = base is None
    base = pathlib.Path(tempfile.mkdtemp(prefix="iia-fault-matrix-")) if base is None else pathlib.Path(base)
    base.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = []

    def case(cid: str, expected: str, fn: Callable[[], bool | tuple[bool, str]]) -> None:
        try:
            got = fn()
            if isinstance(got, tuple):
                ok, detail = bool(got[0]), str(got[1])
            else:
                ok, detail = bool(got), ""
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, f"{type(exc).__name__}: {exc}"
        cases.append({"id": cid, "expected": expected, "ok": ok, "detail": detail[:400]})

    def clean():
        fx = _fresh(base, "clean")
        d = report_verify.verify_detail(fx["root"], fx["out"])
        return d["ok"] and d["integrity_ok"] and d["delivery_state"] == "sealed_unanchored", d.get("errors")
    case("positive.clean_sealed_unanchored", "干净包自洽可读，但本机账本仅 unanchored", clean)

    def tamper_html():
        fx = _fresh(base, "t_html")
        _unlock_write(fx["html"], " ")
        return _expect_invalid(fx, "最终报告", "hash")
    case("negative.tamper_report_html", "verify 失败并指出最终报告哈希", tamper_html)

    def tamper_csv():
        fx = _fresh(base, "t_csv")
        p = fx["root"] / "reports_screen" / FX.DAY / "selected.csv"
        _unlock_write(p, "\n", mode="a")
        return _expect_invalid(fx, "hash", "claims", "重放", "artifact")
    case("negative.tamper_csv", "CSV 改动被哈希/claims 重放命中", tamper_csv)

    def tamper_kv():
        fx = _fresh(base, "t_kv")
        p = fx["out"] / "key_values.json"
        C.set_readonly(p, False)
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["counts"]["selected"] = 99
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return _expect_invalid(fx, "hash", "key_values", "重放")
    case("negative.tamper_key_values", "账本篡改被哈希/重放命中", tamper_kv)

    def tamper_manifest():
        fx = _fresh(base, "t_manifest")
        p = fx["out"] / "generation_manifest.json"
        C.set_readonly(p, False)
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["generation_id"] += "-evil"
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return _expect_invalid(fx, "manifest", "generation", "hash")
    case("negative.tamper_manifest", "generation_manifest 篡改被拒绝", tamper_manifest)

    def tamper_audit():
        fx = _fresh(base, "t_audit")
        p = fx["out"] / "audit_report.json"
        _unlock_write(p, " ")
        return _expect_invalid(fx, "audit_report", "hash")
    case("negative.tamper_audit_report", "audit_report 篡改被 seal 哈希拒绝", tamper_audit)

    def tamper_checker():
        fx = _fresh(base, "t_checker")
        p = fx["root"] / "report_audit.py"
        _unlock_write(p, "\n# tamper\n")
        return _expect_invalid(fx, "checker")
    case("negative.tamper_checker", "检查器被改后 checker_sha256 拒绝", tamper_checker)

    def tamper_plan():
        fx = _fresh(base, "t_plan")
        # 新旧版本分别以 指数投资分析口径规约：定义-判定-应用-验证.md / 历史冻结旧文 为 plan 预映像；两处都篡改，
        # 确保无论夹具版本号指向哪一份都能测到 plan_sha256 拒绝。
        for rel in ("指数投资分析口径规约：定义-判定-应用-验证.md", "docs/history/unified_plan_v3.0.frozen.txt"):
            p = fx["root"] / rel
            if p.is_file():
                _unlock_write(p, "\n修改统一规划\n")
        return _expect_invalid(fx, "plan")
    case("negative.tamper_plan", "统一规划被改后 plan_sha256 拒绝", tamper_plan)

    def tamper_build_id():
        fx = _fresh(base, "t_build")
        p = fx["out"] / "build_info.json"
        C.set_readonly(p, False)
        obj = json.loads(p.read_text(encoding="utf-8"))
        obj["build_id"] = "other"
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return _expect_invalid(fx, "hash", "build_id", "重放")
    case("negative.tamper_build_id", "build_id 或 build_info 改动被拒绝", tamper_build_id)

    def path_escape():
        root = base / "escape" / "repo"
        root.mkdir(parents=True, exist_ok=True)
        a = C.safe_relpath(root, "../outside.txt")
        b = C.safe_relpath(root, "/abs/path")
        c = C.safe_relpath(root, "a/../../b")
        errs = C.validate_artifact_entries(root, [
            {"role": "atlas/build_info.json", "path": "../outside.txt", "bytes": 1, "sha256": "0" * 64}])
        return a is None and b is None and c is None and any("非法" in e or "越界" in e for e in errs), str(errs)
    case("negative.path_escape", "绝对路径/.. 越界被 safe_relpath/清单校验拒绝", path_escape)

    def duplicate_role():
        root = base / "dup" / "repo"
        root.mkdir(parents=True, exist_ok=True)
        (root / "a.txt").write_text("x", encoding="utf-8")
        errs = C.validate_artifact_entries(root, [
            {"role": "atlas/build_info.json", "path": "a.txt", "bytes": 1, "sha256": C.sha256_file(root / "a.txt")},
            {"role": "atlas/build_info.json", "path": "a.txt", "bytes": 1, "sha256": C.sha256_file(root / "a.txt")},
        ])
        return any("重复" in e for e in errs), str(errs)
    case("negative.duplicate_role", "重复 role 被清单校验拒绝", duplicate_role)

    def link_escape():
        root = base / "link" / "repo"
        root.mkdir(parents=True, exist_ok=True)
        outside = base / "link" / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        (outside / "secret.txt").write_text("x", encoding="utf-8")
        link = root / "junction"
        made = False
        try:
            if os.name == "nt":
                r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
                made = r.returncode == 0
            else:
                os.symlink(outside, link, target_is_directory=True)
                made = True
        except Exception:  # noqa: BLE001
            made = False
        if not made:
            try:
                os.symlink(outside, link, target_is_directory=True)
                made = True
            except Exception:  # noqa: BLE001
                made = False
        if not made:
            return False, "无法创建 symlink/junction，测试环境不支持"
        try:
            got = C.safe_relpath(root, "junction/secret.txt")
            return got is None and C.is_link_like(link), f"safe_relpath={got}"
        finally:
            try:
                if os.name == "nt":
                    os.rmdir(link)
                else:
                    link.unlink()
            except OSError:
                pass
    case("negative.symlink_junction_escape", "链接/联接路径被拒绝", link_escape)

    def failure_no_seal():
        fx = _fresh(base, "fail_issue", issue=False)
        report_delivery.build_manifest(fx["root"], fx["out"], day=FX.DAY)
        _unlock_write(fx["html"], "tamper")
        rep = __import__("report_audit").audit(fx["root"], fx["out"])
        ok = (rep.get("passed") is False and rep.get("seal_issued") is False
              and not (fx["out"] / "seal.json").exists()
              and (fx["out"] / "audit_failure.json").is_file())
        return ok, str([c.get("id") for c in rep.get("checks", []) if not c.get("ok")])[:200]
    case("negative.audit_failure_no_seal", "失败只写 audit_failure、不写 seal", failure_no_seal)

    def anchor_missing():
        fx = _fresh(base, "a_missing")
        ledger = fx["root"].parent / ".iia_anchor" / "atlas_v3_ledger.jsonl"
        if ledger.exists():
            ledger.unlink()
        d = report_verify.verify_detail(fx["root"], fx["out"])
        return (d["integrity_ok"] is True and d["ok"] is False
                and d["anchor_state"] == "unavailable"
                and d["delivery_state"] == "sealed_unanchored"), str(d.get("errors"))
    case("negative.anchor_unavailable", "锚账本缺失：自洽但不可交付/不可清理", anchor_missing)

    def anchor_mismatch():
        fx = _fresh(base, "a_mismatch")
        ledger = fx["root"].parent / ".iia_anchor" / "atlas_v3_ledger.jsonl"
        txt = ledger.read_text(encoding="utf-8")
        rec = json.loads(txt.splitlines()[0])
        rec["seal_sha256"] = "0" * 64
        ledger.write_text(json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        d = report_verify.verify_detail(fx["root"], fx["out"])
        return (not d["ok"] and d["delivery_state"] == "invalid"
                and d["anchor_state"] in ("mismatch", "rollback_suspected", "unavailable")), str(d.get("anchor_state"))
    case("negative.anchor_mismatch", "锚期望哈希不符：mismatch/invalid", anchor_mismatch)

    def anchor_revoked():
        fx = _fresh(base, "a_revoked")
        import report_anchor
        ledger = fx["root"].parent / ".iia_anchor" / "atlas_v3_ledger.jsonl"
        report_anchor.record_revoke(ledger, f"atlas/{FX.DAY}", reason="fault-matrix revoke")
        d = report_verify.verify_detail(fx["root"], fx["out"])
        return (not d["ok"] and d["anchor_state"] == "revoked"
                and d["delivery_state"] == "invalid"), str(d.get("errors"))
    case("negative.anchor_revoked", "锚撤销后旧 seal 不再可交付", anchor_revoked)

    def empty_failure_semantics():
        checks = [
            source_rules.empty_status("shares", complete=True, publication_pending=True) == "empty_pending",
            source_rules.empty_status("shares", complete=False) == "missing",
            source_rules.empty_status("candidates", complete=True, confirmed=False) == "empty_pending",
            source_rules.empty_status("candidates", complete=True, confirmed=True) == "verified_empty",
            source_rules.field_status([("a", None, "error"), ("b", None, "error")]) == "source_error",
            source_rules.field_status([("a", 1.0, "ok"), ("b", None, "error")]) == "single_source",
        ]
        return all(checks), str(checks)
    case("negative.empty_vs_failure_semantics", "空响应/失败/单源状态不互换", empty_failure_semantics)

    def cache_no_write_on_failure_or_empty():
        import etf_shares
        old_dir = etf_shares.CACHE_DIR
        etf_shares.CACHE_DIR = base / "cache_guard" / "shares"
        etf_shares.clear_memory_cache()
        try:
            etf_shares.CACHE_DIR.mkdir(parents=True, exist_ok=True)
            def bad(target):
                raise etf_shares.SharesFetchError("mock failure")
            try:
                etf_shares.load_official_shares("2026-12-16", sse_fetcher=bad,
                                                szse_fetcher=lambda t: {})
                failed = False
            except etf_shares.SharesFetchError:
                failed = True
            empty_ok = False
            try:
                out = etf_shares.load_official_shares("2026-12-17", sse_fetcher=lambda t: {},
                                                      szse_fetcher=lambda t: {})
                empty_ok = out == {}
            except Exception:  # noqa: BLE001
                empty_ok = False
            files = list(etf_shares.CACHE_DIR.glob("*.json"))
            return failed and empty_ok and not files, f"failed={failed} empty_ok={empty_ok} files={files}"
        finally:
            etf_shares.CACHE_DIR = old_dir
            etf_shares.clear_memory_cache()
    case("negative.empty_or_failure_not_cached", "失败/空响应不写有效完整缓存", cache_no_write_on_failure_or_empty)

    def hygiene_invalid_not_complete():
        import hygiene
        fx = _fresh(base, "hyg_invalid")
        _unlock_write(fx["html"], " ")
        h = hygiene.check(fx["root"], quiet=True)
        ok = FX.DAY not in h.complete_groups
        fx2 = _fresh(base, "hyg_valid")
        h2 = hygiene.check(fx2["root"], quiet=True)
        return ok and FX.DAY in h2.complete_groups, f"invalid={h.complete_groups} valid={h2.complete_groups}"
    case("negative.hygiene_invalid_not_complete", "无效组不计完整组（清理不会误删）", hygiene_invalid_not_complete)

    result = {"schema": "iia-fault-matrix/1", "total": len(cases),
              "passed": sum(1 for c in cases if c["ok"]), "cases": cases}
    if own:
        try:
            shutil.rmtree(base, ignore_errors=True)
        except OSError:
            pass
    return cases


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cases = run_matrix()
    passed = sum(1 for c in cases if c["ok"])
    out = {"schema": "iia-fault-matrix/1", "total": len(cases), "passed": passed, "cases": cases}
    if argv:
        pathlib.Path(argv[0]).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n",
                                         encoding="utf-8")
    print(json.dumps({"total": len(cases), "passed": passed,
                      "failed": [c["id"] for c in cases if not c["ok"]]}, ensure_ascii=False))
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
