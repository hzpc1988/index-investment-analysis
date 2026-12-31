# -*- coding: utf-8 -*-
"""报告仓库卫生检查（只读）。

阶段 1：只检查，不删除、不移动、不写 manifest 文件。
默认命令：
    python hygiene.py --check
事件入口：
    atlas 成功收尾后调用 check()
    session_start 启动时调用 check()
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sys
from dataclasses import dataclass, field

BASE = pathlib.Path(__file__).resolve().parent


@dataclass
class CheckResult:
    root: str = ""
    latest_group: str = ""
    complete_groups: list[str] = field(default_factory=list)
    old_groups: list[str] = field(default_factory=list)
    legacy_groups: list[str] = field(default_factory=list)
    obsolete_groups: list[str] = field(default_factory=list)
    # v468: single-index profile lifecycle (reports_single/<area>/<code>/<day>)
    single_groups: list[str] = field(default_factory=list)
    single_latest: dict[str, str] = field(default_factory=dict)
    single_obsolete_groups: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    cache_mb: float = 0.0
    temp_dirs: list[str] = field(default_factory=list)
    sensitive: list[str] = field(default_factory=list)
    cleanup_allowed: bool = True
    cleanup_blockers: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return 2 if self.errors else 0


_DATE = re.compile(r"^(20\d{6})$")
_SAFE_NAME = re.compile(r"^[^\\/:*?\"<>|]+$")


def _iso(dirname: str) -> str:
    return f"{dirname[:4]}-{dirname[4:6]}-{dirname[6:]}"


def _inside(root: pathlib.Path, p: pathlib.Path) -> bool:
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _is_link(p: pathlib.Path) -> bool:
    """symlink / junction / Windows reparse point；不跟随链接。"""
    try:
        if p.is_symlink():
            return True
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction) and is_junction(p):
            return True
        st = os.lstat(p)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def _first_link(p: pathlib.Path) -> pathlib.Path | None:
    """返回目录树内首个链接/重解析点（不跟随）；无则 None。"""
    if _is_link(p):
        return p
    stack = [p]
    while stack:
        cur = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for entry in entries:
            try:
                q = pathlib.Path(entry.path)
            except (OSError, ValueError):
                continue
            if _is_link(q):
                return q
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(q)
            except OSError:
                continue
    return None


def _safe_dir(root: pathlib.Path, p: pathlib.Path, errors: list[str]) -> bool:
    if not _inside(root, p):
        errors.append(f"路径越界：{p}")
        return False
    if _is_link(p):
        errors.append(f"拒绝 symlink/junction：{p}")
        return False
    return True


def _report_file(dir_path: pathlib.Path, prefix: str, iso: str) -> pathlib.Path:
    dated = dir_path / f"{prefix}_{iso}.html"
    if dated.is_file():
        return dated
    legacy = dir_path / "report.html"
    return legacy


def _valid_report(p: pathlib.Path) -> bool:
    try:
        return p.is_file() and p.stat().st_size > 100
    except OSError:
        return False


def _date_dirs(root: pathlib.Path, name: str) -> list[pathlib.Path]:
    d = root / name
    if not d.is_dir():
        return []
    out = []
    for child in d.iterdir():
        if child.is_dir() and _DATE.match(child.name):
            out.append(child)
    return sorted(out, key=lambda p: p.name)


def _check_feature3(root: pathlib.Path, result: CheckResult) -> None:
    d = root / "reports"
    if not d.is_dir():
        return
    now = dt.date.today()
    for f in d.iterdir():
        if not f.is_file() or f.suffix.lower() != ".html":
            continue
        m = re.search(r"_分析报告_(\d{8})\.html$", f.name)
        if not m:
            continue
        try:
            day = dt.date(int(m.group(1)[:4]), int(m.group(1)[4:6]), int(m.group(1)[6:]))
        except ValueError:
            result.warnings.append(f"无法解析日期：{f.name}")
            continue
        if (now - day).days > 7:
            result.old_groups.append(f.name)


def _cache_mb(root: pathlib.Path) -> float:
    total = 0
    cache = root / "cache"
    if not cache.is_dir():
        return 0.0
    for base, dirs, files in os.walk(cache, followlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            try:
                total += (pathlib.Path(base) / name).stat().st_size
            except OSError:
                pass
    return round(total / 1024 / 1024, 1)


def _check_single(root: pathlib.Path, r: CheckResult,
                  anchor_cache: dict | None = None) -> None:
    """v468: single-index profile lifecycle.

    Only independently verified, sealed bundles count as complete. Obsolete
    older complete bundles for the same (area, code) are cleanup candidates
    only when a newer complete sealed bundle exists. The latest bundle,
    unsealed groups, and groups with anchor/integrity problems are never
    cleanup candidates; bad sealed bundles block cleanup globally (fail-closed).
    """
    base = root / "reports_single"
    if not os.path.lexists(base):
        return

    def block(blocker: str, message: str) -> None:
        r.cleanup_allowed = False
        if blocker not in r.cleanup_blockers:
            r.cleanup_blockers.append(blocker)
        r.warnings.append(message)

    # v47x：受管单指数树逐级拒绝链接/联接；任意一级异常都只读保留且
    # 全局 fail-closed，绝不把链接别名当封存组或旧组。
    if _is_link(base):
        block("single:reports_single:link", "单指数根目录是链接/重解析点，禁止清理：reports_single")
        return
    if not base.is_dir():
        block("single:reports_single:unexpected_path", "单指数根路径不是目录，禁止清理：reports_single")
        return
    _bad_anchor = {"unavailable", "mismatch", "rollback_suspected", "revoked", "superseded"}
    groups_by_key: dict[tuple[str, str], list[tuple[str, str]]] = {}
    drift_by_key: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for area_dir in sorted(base.iterdir(), key=lambda p: p.name):
        if _is_link(area_dir):
            block(f"single:{area_dir.name}:link", f"单指数区域目录是链接/重解析点，禁止清理：{area_dir.name}")
            continue
        if (not area_dir.is_dir() or not re.fullmatch(r"[A-Za-z0-9_.-]+", area_dir.name)
                or area_dir.name in (".", "..")):
            block(f"single:{area_dir.name}:unexpected_path", f"单指数根下存在意外路径，禁止清理：{area_dir.name}")
            continue
        for code_dir in sorted(area_dir.iterdir(), key=lambda p: p.name):
            arel = f"{area_dir.name}/{code_dir.name}"
            if _is_link(code_dir):
                block(f"single:{arel}:link", f"单指数代码目录是链接/重解析点，禁止清理：{arel}")
                continue
            if (not code_dir.is_dir() or not re.fullmatch(r"[A-Za-z0-9_.-]+", code_dir.name)
                    or code_dir.name in (".", "..")):
                block(f"single:{arel}:unexpected_path", f"单指数区域下存在意外路径，禁止清理：{arel}")
                continue
            for day_dir in sorted(code_dir.iterdir(), key=lambda p: p.name):
                rel = f"{arel}/{day_dir.name}"
                if _is_link(day_dir):
                    block(f"single:{rel}:link", f"单指数日期目录是链接/重解析点，禁止清理：{rel}")
                    continue
                if not day_dir.is_dir() or not _DATE.match(day_dir.name):
                    block(f"single:{rel}:unexpected_path", f"单指数代码下存在意外路径，禁止清理：{rel}")
                    continue
                linked = _first_link(day_dir)
                if linked is not None:
                    block(f"single:{rel}:link", f"单指数报告组内存在链接/重解析点，禁止清理：{rel}")
                    continue
                if (day_dir / ".building").exists():
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"single:{rel}:building")
                    r.warnings.append(f"单指数报告组正在构建（.building），禁止清理：{rel}")
                    continue
                seal_exists = (day_dir / "seal.json").exists()
                try:
                    import report_verify
                    vd = report_verify.verify_single_report_light(
                        root, day_dir, online_anchor=False, anchor_cache=anchor_cache)
                except Exception:  # noqa: BLE001
                    if seal_exists:
                        r.cleanup_allowed = False
                        r.cleanup_blockers.append(f"single:{rel}:verify_exception")
                    r.warnings.append(f"单指数报告组校验异常（只读保留）：{rel}")
                    continue
                astate = str(vd.get("anchor_state") or "unavailable")
                drift_only = bool(vd.get("version_drift_only")) and bool(vd.get("content_integrity_ok"))
                if seal_exists and astate in _bad_anchor:
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"single:{rel}:anchor_{astate}")
                    r.warnings.append(f"单指数锚状态 {astate}，禁止清理：{rel}")
                if seal_exists and not vd.get("integrity_ok") and not drift_only:
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"single:{rel}:integrity_error")
                    r.warnings.append(f"单指数封存包完整性错误，禁止清理：{rel}")
                complete = bool(
                    vd.get("ok") and vd.get("integrity_ok")
                    and astate in ("anchored", "unanchored")
                    and vd.get("delivery_state") in ("sealed_anchored", "sealed_unanchored"))
                key = (area_dir.name, code_dir.name)
                if complete:
                    r.single_groups.append(rel)
                    groups_by_key.setdefault(key, []).append((day_dir.name, rel))
                elif drift_only:
                    drift_by_key.setdefault(key, []).append((day_dir.name, rel))
                    r.warnings.append(f"单指数旧 checker/版本漂移（内容完整）：{rel}")
                else:
                    r.warnings.append(f"单指数报告组不完整/未封存（只读保留）：{rel}")
    obsolete: list[str] = []
    for key, rows in sorted(groups_by_key.items()):
        rows.sort()
        latest_day, latest_rel = rows[-1]
        r.single_latest[f"{key[0]}/{key[1]}"] = latest_day
        for day, rel in rows[:-1]:
            obsolete.append(rel)
        for day, rel in sorted(drift_by_key.get(key, [])):
            if day < latest_day:
                obsolete.append(rel)
            else:
                r.warnings.append(f"单指数漂移组不早于最新有效封存组，保守保留：{rel}")
    for key, rows in sorted(drift_by_key.items()):
        if key not in groups_by_key:
            for _day, rel in rows:
                r.warnings.append(f"单指数漂移组没有更新有效封存组，保守保留：{rel}")
    r.single_obsolete_groups = sorted(set(obsolete))


def check(root: pathlib.Path | None = None, *, quiet: bool = False) -> CheckResult:
    root = (root or BASE).resolve()
    r = CheckResult(root=str(root))
    if not _safe_dir(root, root / "reports_screen", r.errors):
        return r
    screen = {p.name: p for p in _date_dirs(root, "reports_screen")}
    dist = {p.name: p for p in _date_dirs(root, "reports_distribution")}
    atlas = {p.name: p for p in _date_dirs(root, "reports_atlas")}
    all_dates = sorted(set(screen) | set(dist) | set(atlas))
    _bad_anchor = {"unavailable", "mismatch", "rollback_suspected", "revoked", "superseded"}
    _drift_days: list[str] = []
    _anchor_cache: dict = {}
    for day in all_dates:
        iso = _iso(day)
        s = _report_file(screen[day], "选指报告", iso) if day in screen else None
        d = _report_file(dist[day], "估值分布", iso) if day in dist else None
        a = _report_file(atlas[day], "估值分布与选指报告", iso) if day in atlas else None
        sealed_complete = False
        if day in atlas:
            _out = atlas[day]
            if (_out / ".building").exists():
                r.cleanup_allowed = False
                r.cleanup_blockers.append(f"{day}:building")
                r.warnings.append(f"报告组正在构建（.building），禁止清理：{day}")
            _seal_exists = (_out / "seal.json").exists()
        else:
            _seal_exists = False
        if a and _valid_report(a):
            try:
                import report_verify
                # v487：旧封存报告只做轻量验封（封签/哈希/签名/锚账本）；不重放
                # 73 项业务审计。旧 checker/plan/版本漂移不阻塞清理。
                _vd = report_verify.verify_sealed_light(
                    root, atlas[day], online_anchor=False, anchor_cache=_anchor_cache)
                _astate = str(_vd.get("anchor_state") or "unavailable")
                _drift_only = (bool(_vd.get("version_drift_only"))
                               and bool(_vd.get("content_integrity_ok")))
                if _seal_exists and _astate in _bad_anchor:
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"{day}:anchor_{_astate}")
                    r.warnings.append(f"锚状态 {_astate}，禁止报告清理：{day}")
                if _seal_exists and not _vd.get("integrity_ok") and not _drift_only:
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"{day}:integrity_error")
                    r.warnings.append(f"封存包完整性错误，禁止报告清理：{day}")
                if _drift_only:
                    _drift_days.append(day)
                    r.warnings.append(f"旧 checker/规划版本漂移（内容完整，非篡改）：{day}")
                sealed_complete = (bool(_vd.get("ok")) and bool(_vd.get("integrity_ok"))
                                   and not (_out / ".building").exists()
                                   and _astate in ("anchored", "unanchored")
                                   and _vd.get("delivery_state") in (
                                       "sealed_anchored", "sealed_unanchored"))
            except Exception:  # noqa: BLE001
                sealed_complete = False
                if _seal_exists:
                    r.cleanup_allowed = False
                    r.cleanup_blockers.append(f"{day}:verify_exception")
        # v461：legacy 三 HTML 仅可读保留，不作清理候选；仅完整 verify 的 sealed 组为 complete。
        legacy_complete = bool(s and d and a and _valid_report(s) and _valid_report(d) and _valid_report(a))
        if legacy_complete and not sealed_complete:
            r.legacy_groups.append(day)
            r.warnings.append(f"legacy 未封存报告组（只读保留，不自动清理）：{day}")
        complete = bool(sealed_complete)
        if complete:
            r.complete_groups.append(day)
        else:
            r.warnings.append(f"报告组不完整：{day}")
    if r.complete_groups:
        r.latest_group = r.complete_groups[-1]
        r.old_groups = [d for d in r.complete_groups[:-1] if d != r.latest_group]
        # 仅 checker/规划版本漂移且内容完整的旧组，在存在更新有效 sealed 组时才可清理。
        r.obsolete_groups = [d for d in _drift_days
                             if d < r.latest_group and d not in r.complete_groups]
    else:
        r.warnings.append("没有完整的三份报告组")
    _check_feature3(root, r)
    _check_single(root, r, anchor_cache=_anchor_cache)
    # 只看 cache 体积，不读取内容、不删除。
    r.cache_mb = _cache_mb(root)
    for name in (".test_tmp", "pytest-cache-files-0ot1o4wr", "pytest-cache-files-ncfglwmb"):
        p = root / name
        if p.exists():
            r.temp_dirs.append(name)
    for name in ("holdings.json", ".gitee_credential", "gitee_credential.txt"):
        p = root / name
        if p.exists():
            r.sensitive.append(name)
    # 报告目录出现 symlink 是安全问题；只检查，不跟随。
    for name in ("reports_screen", "reports_distribution", "reports_atlas", "reports_single"):
        d = root / name
        if _is_link(d):
            r.errors.append(f"报告目录是 symlink/junction：{name}")
    if not quiet:
        print(f"仓库：{root}")
        print(f"最新完整组：{r.latest_group or '（无）'}")
        print(f"完整组：{len(r.complete_groups)}；旧完整组：{len(r.old_groups)}")
        print(f"cache：{r.cache_mb} MB；临时目录：{len(r.temp_dirs)}")
        if r.sensitive:
            print("敏感文件存在（不读取、不删除）：" + "、".join(r.sensitive))
        for w in r.warnings:
            print(f"WARN {w}")
        for e in r.errors:
            print(f"ERROR {e}")
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="报告仓库只读卫生检查")
    ap.add_argument("--check", action="store_true", help="只读检查（默认）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--quiet", action="store_true", help="只输出错误")
    ap.add_argument("--root", default="", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    r = check(pathlib.Path(a.root) if a.root else None, quiet=a.quiet)
    if a.json:
        print(json.dumps({
            "root": r.root, "latest_group": r.latest_group,
            "complete_groups": r.complete_groups, "old_groups": r.old_groups,
            "legacy_groups": r.legacy_groups, "obsolete_groups": r.obsolete_groups,
            "single_groups": r.single_groups, "single_latest": r.single_latest,
            "single_obsolete_groups": r.single_obsolete_groups,
            "warnings": r.warnings, "errors": r.errors,
            "cache_mb": r.cache_mb, "temp_dirs": r.temp_dirs,
            "sensitive": r.sensitive, "exit_code": r.exit_code,
            "cleanup_allowed": r.cleanup_allowed,
            "cleanup_blockers": r.cleanup_blockers,
        }, ensure_ascii=False))
    return r.exit_code


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
