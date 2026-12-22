# -*- coding: utf-8 -*-
"""发布前治理硬闸门：人工审阅签字 + 行为/规则改动的文档与新报告证据。

只读检查（preflight）由 release.main 在做任何写操作之前调用；
审阅记录由 record_review 在事务备份完成之后写入，失败回滚会删除/恢复它。

规则（v480 起）：
1. 仅当本次正式发布对《指数投资分析Skill方案.md》有版本行/尾注以外的实质修改时，
   才必须有一名审阅人签字（姓名 + 审阅结论），且不能与 git 作者同名；
   签字写入 docs/release_reviews.jsonl，版本 + 结论 + 证据报告可追溯。
   默认且当前唯一接受的审阅人就是用户（仓库所有者）。未经用户明确指令登记授权，
   代码不接受任何其他审阅人或代理代签。
   仅改代码/工具/报告版本（本方案没有实质改版）不要求本方案审阅签字。
2. 如果本次改了“会影响技能实际做法”的代码或规则正文：
   - 生产代码 .py：除发布/文档/测试工具和测试文件外的所有 .py 都算（哪怕只改注释也按改动算，宁可多拦）；
   - 业务规则：口径规约正文有版本行以外的修改；triggers.py 改了启动说法。
   口径规约只有自动版本行变化不算。
   - 《指数投资分析Skill方案.md》必须有版本行/尾注以外的实质修改；
   - 必须有一份版本等于本次目标版本、审计通过且已封存的报告（atlas 或单指数均可）。
   纯文档、测试、发布工具改动不触发该要求。
3. 目标版本还没有报告时，必须先把版本升到目标版本、生成并封存新报告，
   再以 `release.py ... --ver N` 发布（支持 new == old 的既有路径）。

4. “需要审阅签字的新版本”专指：本方案有实质内容修改的正式发布。仓库的
   VERSION 仍统一升版，但纯代码/工具改动、本方案只自动更换版本行时，不要求
   本方案审阅签字；作者不能自己给自己签。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import subprocess

REVIEW_LOG_REL = "docs/release_reviews.jsonl"
PLAN_REL = "指数投资分析Skill方案.md"
DEFAULT_REVIEWER = "用户（仓库所有者）"
RULE_DOCS = frozenset({
    "指数投资分析口径规约：定义-判定-应用-验证.md",
})
# 只影响发布/文档/测试工具的文件：改了它们不视为技能行为或业务规则变化。
NON_BEHAVIOR_PY = frozenset({
    "release.py",
    "release_gates.py",
    "ci_check.py",
    "selfcheck.py",
    "docs_current.py",
    "version_consistency.py",
    "precommit_check.py",
    "install_hooks.py",
    "fault_injection.py",
    "conftest.py",
    "stats/conftest.py",
})
SEAL_GLOBS = ("reports_atlas/*/seal.json", "reports_single/*/*/*/seal.json")


def _git(root: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "core.quotepath=false", *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def _author(root: pathlib.Path) -> str:
    try:
        r = _git(root, "config", "user.name")
        if r.returncode == 0:
            return r.stdout.strip()
    except OSError:
        pass
    return ""


def is_behavior_change(rel: str) -> bool:
    """是否是用户可见行为代码或规则文件的改动。"""
    rel = rel.replace("\\", "/").lstrip("./")
    if not rel.endswith(".py"):
        return False
    if rel in NON_BEHAVIOR_PY or rel.startswith("tests/"):
        return False
    if rel.startswith("stats/") and pathlib.PurePosixPath(rel).name.startswith("test_"):
        return False
    return True


def _substantive_diff_lines(diff_text: str) -> list[str]:
    """从 unified diff 里剔掉版本行/尾注，只留实质修改。"""
    out = []
    for line in diff_text.splitlines():
        if not line or line[0] not in "+-" or line.startswith(("+++", "---")):
            continue
        s = line[1:].strip()
        if not s:
            continue
        if re.match(r"^\*\*版本\s*\d+\*\*（\d{4}-\d{2}-\d{2}）$", s):
            continue
        if re.match(r"^\*版本\s*\*\*\d+\*\*（\d{4}-\d{2}-\d{2}）", s):
            continue
        out.append(s)
    return out


def substantive_doc_change(root: pathlib.Path, rel: str) -> tuple[bool, str]:
    """某个文档相对 HEAD 是否有版本行/尾注以外的实质改动。"""
    try:
        r = _git(root, "diff", "-U0", "HEAD", "--", rel)
    except OSError as exc:
        return False, f"无法执行 git diff：{exc}"
    if r.returncode != 0:
        return False, f"无法读取 {rel} 改动：{r.stderr.strip()[:200]}"
    lines = _substantive_diff_lines(r.stdout)
    if not lines:
        return False, f"{rel} 只有版本行/尾注变化（或无改动），没有实质修改"
    return True, ""


def substantive_plan_change(root: pathlib.Path) -> tuple[bool, str]:
    """Skill方案 相对 HEAD 是否有版本行/尾注以外的实质改动。"""
    return substantive_doc_change(root, PLAN_REL)


def find_new_report_evidence(root: pathlib.Path, version: int) -> list[str]:
    """返回版本匹配、审计通过、状态为已封存且摘要一致的新报告路径。"""
    root = pathlib.Path(root)
    found: list[str] = []
    for pat in SEAL_GLOBS:
        for seal_path in sorted(root.glob(pat)):
            try:
                seal = json.loads(seal_path.read_text(encoding="utf-8"))
                if int(seal.get("version", -1)) != int(version):
                    continue
                if seal.get("audit_passed") is not True:
                    continue
                rep = seal.get("report") or {}
                rel = str(rep.get("path") or "")
                if not rel:
                    continue
                rp = (root / rel).resolve()
                try:
                    rp.relative_to(root.resolve())
                except ValueError:
                    continue
                if not rp.is_file():
                    continue
                got = hashlib.sha256(rp.read_bytes()).hexdigest()
                if got != str(rep.get("sha256") or "").lower():
                    continue
                state = ""
                ds = seal_path.parent / "delivery_state.json"
                if ds.is_file():
                    try:
                        state = str(json.loads(ds.read_text(encoding="utf-8"))
                                    .get("delivery_state") or "")
                    except Exception:
                        state = ""
                state = state or str(seal.get("status") or "")
                if not (state.startswith("sealed") or state in ("sealed", "sealed_anchored",
                                                                 "sealed_unanchored")):
                    continue
                if rel not in found:
                    found.append(rel)
            except Exception:
                continue
    return found


def read_reviews(root: pathlib.Path) -> list[dict]:
    p = pathlib.Path(root) / REVIEW_LOG_REL
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except Exception:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def choose_review(root: pathlib.Path, version: int, reviewed_by: str = "",
                  reviewed_note: str = "") -> tuple[dict | None, str]:
    """选择本次审阅记录：优先用本次传入的签字；否则复用同版本已登记签字。"""
    reviewed_by = (reviewed_by or "").strip()
    reviewed_note = (reviewed_note or "").strip()
    author = _author(root)
    if reviewed_by or reviewed_note:
        if not reviewed_by:
            return None, "必须填写审阅人姓名（--reviewed-by）"
        if not reviewed_note:
            return None, "必须填写审阅结论（--review-note）"
        if reviewed_by != DEFAULT_REVIEWER:
            return None, (f"审阅人必须是 {DEFAULT_REVIEWER}；未经用户明确授权，不接受其他人或代理代签"
                          f"（收到：{reviewed_by}）")
        if author and reviewed_by == author:
            return None, "审阅人不能与 git 作者同名：人工审阅必须由另一人完成"
        return {
            "version": int(version),
            "reviewed_by": reviewed_by,
            "reviewed_at": dt.date.today().isoformat(),
            "note": reviewed_note,
            "author": author,
        }, ""
    for obj in reversed(read_reviews(root)):
        try:
            if int(obj.get("version", -1)) == int(version) and obj.get("reviewed_by") == DEFAULT_REVIEWER \
                    and obj.get("note"):
                return obj, ""
        except Exception:
            continue
    return None, ("缺少人工审阅签字：审阅人是 用户（仓库所有者）；未经用户明确授权不接受其他人代签。"
                  "发布必须带 --reviewed-by 姓名 --review-note 审阅结论，且不能由作者自己签")


def preflight(root: pathlib.Path, files: list[str], old: int, new: int,
              reviewed_by: str = "", reviewed_note: str = "") -> tuple[bool, dict]:
    """只读发布前检查；返回 (ok, info)。"""
    root = pathlib.Path(root)
    errors: list[str] = []
    behavior = sorted({f for f in files if is_behavior_change(f)})
    # 规则文档的自动版本行变化不算规则改动；只有正文实质变化才触发。
    for rel in sorted(RULE_DOCS):
        if rel in files and rel not in behavior:
            ok_rule, _why = substantive_doc_change(root, rel)
            if ok_rule:
                behavior.append(rel)
    behavior = sorted(set(behavior))
    plan_changed = False
    if PLAN_REL in files:
        plan_changed, why = substantive_plan_change(root)
        if behavior and not plan_changed:
            errors.append("行为/规则改动必须同次实质修改《指数投资分析Skill方案.md》"
                          "（只改版本行/尾注不算）" + (f"：{why}" if why else ""))
    elif behavior:
        errors.append("行为/规则改动必须同次实质修改《指数投资分析Skill方案.md》")
    reports: list[str] = []
    if behavior:
        reports = find_new_report_evidence(root, new)
        if not reports:
            errors.append(
                f"行为/规则改动必须带版本v{new}的新报告证据：需一份 audit_passed=true、"
                f"已封存且报告摘要一致的新报告。请先把版本升到v{new}、生成并封存报告，"
                f"再以 `--ver {new}` 发布；不能只改文字声称已验证。"
            )
    review = None
    if plan_changed:
        review, why = choose_review(root, new, reviewed_by, reviewed_note)
        if review is None:
            errors.append(why)
    if errors:
        for e in errors:
            print(f"  ✗ 发布治理闸门：{e}")
        return False, {}
    info = {
        "behavior_change": bool(behavior),
        "behavior_files": behavior,
        "reports": reports,
        "review": review,
        "plan_changed": bool(plan_changed),
    }
    if review:
        print(f"  ✓ 人工审阅签字：{review.get('reviewed_by')}（v{new}）")
    else:
        print("  ✓ 本方案无实质改版：不要求本方案审阅签字（仍执行自动检查）")
    if behavior:
        print(f"  ✓ 行为/规则改动 {len(behavior)} 个文件；Skill方案已实质修改；"
              f"新报告证据 {len(reports)} 份（v{new}）")
    return True, info


def record_review(root: pathlib.Path, version: int, info: dict) -> bool:
    """把审阅签字写入 docs/release_reviews.jsonl（同版本同签字幂等）。"""
    root = pathlib.Path(root)
    review = dict((info or {}).get("review") or {})
    if not review:
        return True
    if not review.get("reviewed_by") or not review.get("note"):
        print("  ✗ 审阅记录缺少审阅人或结论，拒绝发布")
        return False
    p = root / REVIEW_LOG_REL
    existing = read_reviews(root)
    key = (int(version), str(review.get("reviewed_by")), str(review.get("note")))
    for obj in existing:
        try:
            if (int(obj.get("version", -1)), str(obj.get("reviewed_by")),
                    str(obj.get("note"))) == key:
                return True
        except Exception:
            continue
    rec = {
        "version": int(version),
        "reviewed_by": str(review.get("reviewed_by")),
        "reviewed_at": str(review.get("reviewed_at") or dt.date.today().isoformat()),
        "note": str(review.get("note")),
        "author": str(review.get("author") or _author(root)),
        "behavior_change": bool((info or {}).get("behavior_change", False)),
        "evidence_reports": list((info or {}).get("reports") or []),
    }
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as exc:
        print(f"  ✗ 写审阅记录失败：{type(exc).__name__}: {exc}")
        return False
    return True
