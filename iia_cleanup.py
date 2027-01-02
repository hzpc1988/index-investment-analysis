#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""iia_cleanup.py —— 指数投资分析的本地残留清理（v487 起只由显式维护命令执行）。

只清 Gitee main 上本来就没有、且已经过期或无效的本地运行产物：
  1. cache/       调用仓库官方 cache_gc.py：默认只读；本脚本 --apply 时传 --apply。
                  官方默认阈值：.tmp>1h、派生缓存 TTL 7 天、目标 390MB；
                  主缓存是数据真源，官方规定永不自动删。
  2. reports_*    调用仓库官方 hygiene.py --check --json 分组：
                  只保留最新完整组；被封签有效更新组取代的旧组删除（删前轻量复验，
                  不重放旧报告业务审计）；旧 checker/版本漂移不阻塞清理；
                  legacy 未封存组只读保留，不完整/损坏/构建中/链接组不自动删。
  3. *.log        仓库根目录日志（一次性调试/运行日志）。
  4. __pycache__  字节码缓存（可再生）。
  5. 临时目录     .pytest_tmp/.test_tmp/_test_tmp/.pytest_cache/pytest-cache-files-*/pytest-of-*。
  6. _sync_conflicts  默认不删：sync_resolve 的 local/ 可能是本地改动被覆盖前的唯一回滚副本；
                  只有用户明确同意后才用 --purge-conflicts 手工清除。
  7. .iia_traces  报告清理后，按仍保留报告（reports_atlas / reports_single / reports_screen /
                  reports_distribution）、仓库根 historical_archive_reuse_authorization.json
                  或 docs/*archive_provenance.json 重新扫描引用，只回收不再被引用的历史
                  目录/文件；引用根扫描有任何错误即整批跳过并失败。名称内嵌创建 PID 且
                  该进程仍存活的自动 trace（atlas-attempt-*/single-*）与当前
                  IIA_P1A_TRACE_DIR 指向的 trace 视为活动工件，跳过并报告；.building
                  构建中整批拒绝并失败；含链接/重解析点、跨文件系统、硬链接或解析越界
                  的候选一律拒绝。

永不删除：.iia_sync.json（remote_sync 安装/同步基线）、holdings.json（用户持仓）、
凭据/密钥类文件、cache 主缓存与官方审计清单、最新完整报告组、当日进行中的报告、
仍被保留报告/授权引用的 trace、当前 IIA_P1A_TRACE_DIR 指向或名称内嵌 PID 仍存活的
自动 trace。

审计记录写在仓库内被忽略的 cache/.gc/cleanup_audit.jsonl（官方缓存审计区；可用 IIA_CLEANUP_AUDIT 覆盖），
只记触发入口/路径/大小/结果，不读用户内容，不会被 Gitee 跟踪或同步。
任何官方工具失败、警告、输出异常都以非零退出，不再把部分失败报成“清理完成”。

入口（v487 职责收口）：
  · atlas.py / analyze.py / run.py / screen.py / distribution.py 分析入口：
    不执行任何清理；run_guarded_cli 仅执行业务。
  · 分析/查询入口不触发清理；只由显式维护命令执行。
  · 手工维护：python iia_cleanup.py [--apply] [--purge-conflicts]
  · 环境变量 IIA_NO_AUTO_CLEANUP=1 与 --no-cleanup 保留兼容；默认即不自动清理。
  · 显式维护 --apply 失败以非零退出如实报告；审计写 cache/.gc/cleanup_audit.jsonl。
  · 测试/CI 临时目录由 pytest/CI 自行清理；分析入口绝不删除测试垃圾。

用法：
  python iia_cleanup.py            # 只读：列出将清理什么
  python iia_cleanup.py --apply    # 真正清理
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import datetime as dt
import fnmatch
import io
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
from typing import Any

sys.dont_write_bytecode = True

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_REPO = HERE
REPORT_DIRS = ("reports_atlas", "reports_screen", "reports_distribution")
DATE_RE = re.compile(r"^\d{8}$")


def audit_log_path(repo: str | os.PathLike | None = None) -> pathlib.Path:
    """审计日志：默认放仓库内被 .gitignore 忽略的 cache/.gc/（官方缓存审计区）。

    不放用户家目录：DSH 等沙箱只允许写工作区，写家目录会让自动清理误报失败。
    """
    override = os.environ.get("IIA_CLEANUP_AUDIT", "").strip()
    if override:
        return pathlib.Path(override).expanduser()
    base = pathlib.Path(repo).resolve() if repo is not None else DEFAULT_REPO.resolve()
    return base / "cache" / ".gc" / "cleanup_audit.jsonl"

#: 官方 v383 报告文件集（只有“最新完整组/当日进行中”的预期文件才算有效报告）
REPORT_FILES = {
    "reports_atlas": {".atlas_meta.json", "build_info.json", "README.txt", "seal.json", "key_values.json"},
    "reports_screen": {"birth_certificates.json", "build_info.json", "display_manifest.json",
                       "number_manifest.json", "rejected.csv", "report.md", "results.json",
                       "selected.csv", "size_unknown.csv", "unjudged.csv"},
    "reports_distribution": {"birth_certificates.json", "build_info.json", "display_manifest.json",
                             "distribution_PB.csv", "distribution_PE.csv", "distribution_PS.csv",
                             "distribution_PE_main.csv", "distribution_PB_main.csv",
                             "distribution_PS_main.csv", "distribution_main_manifest.json",
                             "failures.json", "history_manifest.json", "number_manifest.json",
                             "report.md"},
}
REPORT_HTML = {
    "reports_atlas": "估值分布与选指报告_{iso}.html",
    "reports_screen": "选指报告_{iso}.html",
    "reports_distribution": "估值分布_{iso}.html",
}

#: 官方缓存目录结构（v383）。只用于“识别并报告”，不做逐文件哈希认证。
CACHE_AREAS = {"cn", "hk", "us"}
CACHE_PLAIN = {"etf", "fund_enrich", "universe"}
CACHE_BY_AREA = {"fs", "fundamental", "index", "raw_fundamental", "scheme", "screen", "tracking"}
CACHE_DERIVED_KINDS = {"criteria", "daily", "distribution", "pcts"}

#: 根目录下属于临时/冲突残留的目录名或前缀
TEMP_EXACT = {".pytest_tmp", ".test_tmp", "_test_tmp", ".pytest_cache"}
TEMP_PREFIX = ("pytest-cache-files-", "pytest-of-")
CONFLICT_DIR = "_sync_conflicts"

#: .iia_traces 生命周期清理（v49x）：只回收未被仍保留报告/授权引用的历史 trace。
#: 引用根 = 仍保留的 reports_* 文件 + 仓库根复用授权文件 + docs 归档溯源文件；
#: 不扫描 reports_failed（失败留档不是有效报告，且主流程会单独清理），也不跟随任何链接。
TRACE_DIRNAME = ".iia_traces"
TRACE_REPORT_DIRS = REPORT_DIRS + ("reports_single",)
TRACE_AUTH_FILES = ("historical_archive_reuse_authorization.json",)
TRACE_EXTRA_REF_GLOBS = ("docs/*archive_provenance.json",)
#: 自动生成的 trace 名内嵌创建进程 PID；仅名称完全符合自动格式时识别。
TRACE_PID_PATTERNS = (
    re.compile(r"atlas-attempt-[0-9]{8}-[0-9]{6}-(?P<pid>[0-9]+)"),
    re.compile(r"single-[0-9]{8}-[0-9]{6}-(?P<pid>[0-9]+)-.+"),
)

#: 用户/凭据/官方本地状态：即使不在 .iia_sync.json 里也永不自动删
PROTECTED_EXACT = {
    ".iia_sync.json", "holdings.json", ".gitee_credential", "gitee_credential.txt",
    "lixinger_token.txt", "cache", "reports_atlas", "reports_screen",
    "reports_distribution",
}
PROTECTED_GLOBS = ("*_token.txt", "*_credential.txt", ".secrets", "_secrets")


def _is_link(p: pathlib.Path) -> bool:
    """symlink 或 Windows junction 都视为链接，不跟随、不删除指向物。"""
    try:
        if p.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction is not None and isjunction(p):
            return True
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode):
            return True
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(attrs & reparse)
    except OSError:
        return False


def _cache_kind(inner: tuple[str, ...]) -> str | None:
    """inner 为 cache/ 之后的路径分段；能识别为官方结构才返回类别。"""
    if not inner:
        return None
    top = inner[0]
    n = len(inner)
    if top == "derived" and n >= 3 and inner[1] in CACHE_DERIVED_KINDS:
        return "derived"
    if top == ".gc" and n == 2 and inner[1] == "cleanup_audit.jsonl":
        return "audit"
    if top == ".gc" and n == 2 and inner[1] == "cleanup.lock":
        return "audit"
    if top == ".gc" and n == 2 and inner[1].startswith("manifest-") and inner[1].endswith(".json"):
        return "audit"
    if top == ".prefetch" and n >= 2:
        return "prefetch"
    if top in CACHE_PLAIN and n == 2 and inner[1].endswith(".json"):
        return top
    if top == "etf_metrics":
        if n == 2 and inner[1].endswith(".json"):
            return top
        if n == 3 and re.fullmatch(r"v\d+[A-Za-z0-9_]*", inner[1]) and inner[2].endswith(".json"):
            return top
    if top == "constituents" and n == 3 and inner[1] in CACHE_AREAS and inner[2].endswith(".json"):
        return top
    if top in CACHE_BY_AREA and n == 3 and inner[1] in CACHE_AREAS and inner[2].endswith(".json"):
        return top
    return None


def _expected_report(top: str, day: str, name: str) -> bool:
    if name in REPORT_FILES[top]:
        return True
    iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    return name == REPORT_HTML[top].format(iso=iso)


def _size(path: pathlib.Path) -> tuple[int, int]:
    """(文件数, 字节数)；不跟随符号链接。"""
    if _is_link(path):
        return (0, 0)
    if path.is_file():
        try:
            return (1, path.stat().st_size)
        except OSError:
            return (1, 0)
    files = total = 0
    if path.is_dir():
        for dp, dns, fns in os.walk(path, followlinks=False):
            dns[:] = [d for d in dns if not _is_link(pathlib.Path(dp) / d)]
            for fn in fns:
                try:
                    st = os.lstat(os.path.join(dp, fn))
                    if stat.S_ISREG(st.st_mode):
                        files += 1
                        total += st.st_size
                except OSError:
                    pass
    return (files, total)


def _onerror(func, p, excinfo):  # pragma: no cover - Windows 只读文件兜底
    try:
        os.chmod(p, stat.S_IWRITE)
        func(p)
    except OSError:
        raise excinfo[1]


def _inside(repo: pathlib.Path, p: pathlib.Path) -> bool:
    try:
        p.resolve().relative_to(repo.resolve())
        return True
    except (OSError, ValueError):
        return False


def _gc_unsafe_reason(repo: pathlib.Path) -> str | None:
    """M-07：cache / cache/.gc 及其中间路径不得为链接/重解析点，也不能是普通文件。"""
    try:
        repo = pathlib.Path(repo).resolve()
    except OSError:
        return "仓库路径无法解析"
    cache_dir = repo / "cache"
    if _is_link(cache_dir):
        return "cache 目录是链接/重解析点"
    if os.path.lexists(cache_dir):
        try:
            if not cache_dir.is_dir():
                return "cache 不是目录"
        except OSError:
            return "cache 不可访问"
    gc_dir = cache_dir / ".gc"
    if _is_link(gc_dir):
        return "cache/.gc 是链接/重解析点"
    if os.path.lexists(gc_dir):
        try:
            if not gc_dir.is_dir():
                return "cache/.gc 不是目录"
        except OSError:
            return "cache/.gc 不可访问"
        if not _inside(repo, gc_dir):
            return "cache/.gc 位于仓库之外"
    return None


def _fixed_file_unsafe_reason(path: pathlib.Path) -> str | None:
    """M-11：固定审计/锁文件必须是单链接普通文件，拒绝 symlink/hardlink/重解析点。"""
    if not os.path.lexists(path):
        return None
    if _is_link(path):
        return "是链接/重解析点"
    try:
        st = os.lstat(path)
    except OSError:
        return "无法读取元数据"
    if not stat.S_ISREG(st.st_mode):
        return "不是普通文件"
    if getattr(st, "st_nlink", 1) != 1:
        return "存在多个硬链接（nlink != 1）"
    attrs = getattr(st, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if attrs & reparse:
        return "是重解析点"
    return None


def _gc_fixed_files_unsafe_reason(repo: pathlib.Path) -> str | None:
    lock_path = pathlib.Path(repo) / "cache" / ".gc" / "cleanup.lock"
    audit_path = audit_log_path(repo)
    for path in (lock_path, audit_path):
        reason = _fixed_file_unsafe_reason(path)
        if reason is not None:
            return f"{path.name} {reason}"
    return None


def _open_fixed_regular(path: pathlib.Path, *, append: bool = False):
    """以不跟随链接方式打开固定文件，打开前后校验 regular/nlink==1/同 inode。"""
    reason = _fixed_file_unsafe_reason(path)
    if reason is not None:
        raise OSError(f"拒绝打开不安全的固定文件 {path}：{reason}")
    flags = os.O_RDWR | os.O_CREAT
    if append:
        flags |= os.O_APPEND
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o600)
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            raise OSError("固定文件不是普通文件")
        if getattr(fst, "st_nlink", 1) != 1:
            raise OSError("固定文件存在多个硬链接")
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if getattr(fst, "st_file_attributes", 0) & reparse:
            raise OSError("固定文件是重解析点")
        if _is_link(path):
            raise OSError("固定文件打开时变成链接/重解析点")
        try:
            pst = os.lstat(path)
            if (getattr(pst, "st_ino", 0) and getattr(fst, "st_ino", 0)
                    and (pst.st_dev, pst.st_ino) != (fst.st_dev, fst.st_ino)):
                raise OSError("固定文件路径与打开句柄身份不一致")
        except FileNotFoundError:
            raise OSError("固定文件路径在打开后消失")
        if append:
            return os.fdopen(fd, "a", encoding="utf-8", newline="\n")
        return os.fdopen(fd, "r+b")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def _run_official(repo: pathlib.Path, args: list[str]) -> tuple[int, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        r = subprocess.run([sys.executable, *args], cwd=str(repo), env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as e:  # noqa: BLE001
        return 1, f"{type(e).__name__}: {e}"


def _hygiene(repo: pathlib.Path) -> tuple[dict | None, str]:
    rc, out = _run_official(repo, ["hygiene.py", "--check", "--json"])
    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                pass
    if rc != 0:
        detail = ("；".join(data.get("errors", [])) if isinstance(data, dict) else "") or out.strip()[-300:]
        return None, f"hygiene 退出码 {rc}：{detail}"
    if data is None:
        return None, f"hygiene 输出无法解析（rc={rc}）：{out.strip()[-300:]}"
    schema = {"latest_group": str, "complete_groups": list, "old_groups": list,
              "warnings": list, "errors": list,
              "single_groups": list, "single_latest": dict,
              "single_obsolete_groups": list,
              "cleanup_allowed": bool, "cleanup_blockers": list}
    if any(k not in data or not isinstance(data[k], typ) for k, typ in schema.items()):
        return None, "hygiene JSON 缺少约定字段或类型不符（拒绝按不完整结果删报告）"
    for key in ("single_groups", "single_obsolete_groups", "cleanup_blockers"):
        if any(not isinstance(x, str) for x in data.get(key) or []):
            return None, f"hygiene JSON {key} 元素类型不符（拒绝按不完整结果删报告）"
    if any(not isinstance(k, str) or not isinstance(v, str)
           for k, v in (data.get("single_latest") or {}).items()):
        return None, "hygiene JSON single_latest 类型不符（拒绝按不完整结果删报告）"
    if data.get("errors"):
        return None, "hygiene 报错：" + "; ".join(data["errors"])
    if data.get("cleanup_allowed") is not True and data.get("cleanup_allowed") is not False:
        return None, "hygiene JSON cleanup_allowed 类型非法（拒绝删报告）"
    if data.get("cleanup_allowed") is True and data.get("cleanup_blockers"):
        return None, "hygiene JSON cleanup_allowed=true 但 blockers 非空（拒绝删报告）"
    return data, ""


def _single_target_checked(repo: pathlib.Path, rel: Any) -> tuple[pathlib.Path | None, str]:
    """删除前逐级核验 reports_single/<area>/<code>/<day>：拒链接且 resolved 不越界。"""
    if not isinstance(rel, str):
        return None, "候选不是字符串"
    parts = rel.split("/")
    if len(parts) != 3:
        return None, "候选路径层数不是 3"
    for part in parts:
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".", "..")
                or part.endswith(".")):
            return None, f"候选路径段非法：{part!r}"
    if not DATE_RE.match(parts[2]):
        return None, "候选日期目录名非法"
    repo_p = pathlib.Path(repo)
    if _is_link(repo_p):
        return None, "repo 是链接/重解析点"
    cur = repo_p
    for label in ("reports_single", *parts):
        cur = cur / label
        if not os.path.lexists(cur):
            return None, f"路径不存在：{label}"
        if _is_link(cur):
            return None, f"路径含链接/重解析点：{label}"
        if not cur.is_dir():
            return None, f"路径不是目录：{label}"
    repo_res = repo_p.resolve()
    base_guard = repo_res / "reports_single"
    target_res = cur.resolve()
    try:
        inside_parts = target_res.relative_to(base_guard).parts
    except ValueError:
        return None, "resolved 路径越出受管 reports_single"
    if inside_parts != tuple(parts):
        return None, "resolved 路径与声明坐标不一致"
    if target_res.name != parts[2] or target_res.parent.name != parts[1] \
            or target_res.parent.parent.name != parts[0]:
        return None, "resolved 路径层级不一致"
    return cur, ""


def _trace_names_from_text(text: str) -> set[str]:
    """从任意文本提取 .iia_traces/<name> 的顶层引用名（结构化解析失败时的兜底）。"""
    names: set[str] = set()
    if TRACE_DIRNAME not in text:
        return names
    for m in re.finditer(r"\.iia_traces(?:\\\\|\\|/)+(?P<name>[^\\/\"'<>\r\n\t]+)", text):
        name = m.group("name").strip()
        if name and name not in (".", ".."):
            names.add(name)
    return names


def _trace_names_from_value(value: Any, out: set[str]) -> None:
    """递归收集 JSON 字符串中的 .iia_traces/<name> 引用（按原字符串精确解析）。"""
    if isinstance(value, str):
        if TRACE_DIRNAME in value:
            norm = value.replace("\\", "/")
            for m in re.finditer(r"(?<![A-Za-z0-9._-])\.iia_traces/([^/]+)", norm):
                name = m.group(1)
                if name and name not in (".", ".."):
                    out.add(name)
    elif isinstance(value, dict):
        for k, v in value.items():
            _trace_names_from_value(k, out)
            _trace_names_from_value(v, out)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _trace_names_from_value(item, out)


def _collect_trace_references(repo: pathlib.Path) -> tuple[set[str], dict]:
    """扫描仍保留报告的引用根，返回 (被引用 trace 名集合, 扫描摘要)。

    任何读不到/解析不了的引用根都记入 errors；调用方据此整批跳过 trace 删除，
    不把“扫描不完整”当成“没有引用”。reports_failed 不在引用根内。
    """
    refs: set[str] = set()
    errors: list[str] = []
    hit_files: list[str] = []
    scanned = 0

    def _rel(p: pathlib.Path) -> str:
        try:
            return p.relative_to(repo).as_posix()
        except ValueError:
            return str(p)

    def _scan(p: pathlib.Path) -> None:
        nonlocal scanned
        rel = _rel(p)
        if _is_link(p):
            errors.append(f"引用文件是链接/重解析点：{rel}")
            return
        try:
            data = p.read_bytes()
        except OSError as exc:
            errors.append(f"引用文件不可读：{rel} → {type(exc).__name__}: {exc}")
            return
        scanned += 1
        if TRACE_DIRNAME.encode("utf-8") not in data:
            return
        hit_files.append(rel)
        text = data.decode("utf-8-sig", errors="replace")
        if p.suffix.lower() == ".json":
            try:
                obj = json.loads(text)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"引用文件 JSON 不可解析（拒绝按不完整引用集删除）：{rel} → "
                              f"{type(exc).__name__}: {exc}")
                return
            _trace_names_from_value(obj, refs)
        refs.update(_trace_names_from_text(text))

    def _walk_error(exc: OSError) -> None:
        errors.append(f"引用根遍历失败：{type(exc).__name__}: {exc}")

    for top in TRACE_REPORT_DIRS:
        base = repo / top
        if not os.path.lexists(base):
            continue
        if _is_link(base):
            errors.append(f"报告根是链接/重解析点：{top}")
            continue
        if not base.is_dir():
            errors.append(f"报告根不是目录：{top}")
            continue
        for dp, dns, fns in os.walk(base, topdown=True, followlinks=False, onerror=_walk_error):
            dp_p = pathlib.Path(dp)
            for d in list(dns):
                q = dp_p / d
                if _is_link(q):
                    errors.append(f"引用根含链接/重解析点目录：{_rel(q)}")
                    dns.remove(d)
            for fn in fns:
                _scan(dp_p / fn)
    for name in TRACE_AUTH_FILES:
        p = repo / name
        if not os.path.lexists(p):
            continue
        if _is_link(p) or not p.is_file():
            errors.append(f"授权引用文件必须是普通文件：{name}")
            continue
        _scan(p)
    for pattern in TRACE_EXTRA_REF_GLOBS:
        parent = repo / pathlib.PurePosixPath(pattern).parts[0]
        if not os.path.lexists(parent):
            continue
        if _is_link(parent) or not parent.is_dir():
            errors.append(f"引用根目录不是普通目录：{parent.relative_to(repo).as_posix()}")
            continue
        for p in sorted(repo.glob(pattern)):
            if _is_link(p) or not p.is_file():
                errors.append(f"归档溯源引用文件必须是普通文件：{p.relative_to(repo).as_posix()}")
                continue
            _scan(p)
    return refs, {
        "files_scanned": scanned,
        "files_with_references": hit_files,
        "errors": errors,
    }


def _trace_active_markers(repo: pathlib.Path) -> list[str]:
    """仍保留报告目录中的 .building 标记：存在则本次跳过全部 trace 删除。"""
    markers: list[str] = []

    def _walk_error(exc: OSError) -> None:
        raise exc

    for top in TRACE_REPORT_DIRS:
        base = repo / top
        if not base.is_dir() or _is_link(base):
            continue
        for dp, dns, fns in os.walk(base, topdown=True, followlinks=False,
                                    onerror=_walk_error):
            dp_p = pathlib.Path(dp)
            dns[:] = [d for d in dns if not _is_link(dp_p / d)]
            if ".building" in fns:
                for name in fns:
                    if name == ".building":
                        markers.append((dp_p / name).relative_to(repo).as_posix())
    return markers


def _trace_env_protected_names(repo: pathlib.Path, base: pathlib.Path) -> set[str]:
    """当前进程环境变量指向的 trace 目录也视为活动工件，永不删除。"""
    out: set[str] = set()
    raw = os.environ.get("IIA_P1A_TRACE_DIR", "").strip()
    if not raw:
        return out
    for m in re.finditer(r"\.iia_traces[/\\]+([^/\\]+)", raw):
        name = m.group(1).strip()
        if name and name not in (".", ".."):
            out.add(name)
    try:
        p = pathlib.Path(raw).expanduser()
        if not p.is_absolute():
            p = repo / p
        p = p.resolve()
        if p.parent == base.resolve():
            out.add(p.name)
    except OSError:
        pass
    return out


def _trace_pid_from_name(name: str) -> int | None:
    """自动生成的 trace 名内嵌的创建进程 PID；非自动命名返回 None。"""
    for pat in TRACE_PID_PATTERNS:
        m = pat.fullmatch(name)
        if m is not None:
            try:
                return int(m.group("pid"))
            except (TypeError, ValueError):
                return None
    return None


def _trace_pid_alive(pid: int) -> bool:
    """判断 PID 是否仍存活；Windows 上绝不能用 os.kill(pid, 0)（会终止进程）。"""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        if pid > 0xFFFFFFFF:
            return False
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [
            ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            # ERROR_ACCESS_DENIED：进程存在但无权查询，保守当作活动。
            return ctypes.get_last_error() == 5
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OverflowError, ValueError):
        return False
    except OSError:
        return True
    return True


def _inspect_trace_entry(base: pathlib.Path, entry: pathlib.Path
                         ) -> tuple[int, int, float, str | None]:
    """递归核验候选 trace：返回 (文件数, 字节数, 最新 mtime, 不安全原因)。

    不跟随链接；拒绝链接/重解析点、解析越界、多硬链接、非普通文件与读不到的树。
    """
    files = 0
    total = 0
    try:
        st = os.lstat(entry)
        latest = float(st.st_mtime)
        base_dev = os.lstat(base).st_dev
        if _is_link(entry):
            return 0, 0, latest, "是链接/重解析点"
        if st.st_dev != base_dev:
            return 0, 0, latest, "与 .iia_traces 不在同一文件系统/设备（疑似挂载点）"
        if stat.S_ISREG(st.st_mode):
            if getattr(st, "st_nlink", 1) != 1:
                return 0, 0, latest, "存在多个硬链接"
            if not _inside(base, entry):
                return 0, 0, latest, "解析后越出 .iia_traces"
            return 1, int(st.st_size), latest, None
        if not stat.S_ISDIR(st.st_mode):
            return 0, 0, latest, "不是普通文件或目录"
        entry_dev = st.st_dev
        entry_res = entry.resolve()
        if entry_res.parent != base.resolve():
            return 0, 0, latest, "不是 .iia_traces 的直接子项/解析路径不一致"
        walk_errors: list[OSError] = []

        def _walk_error(exc: OSError) -> None:
            walk_errors.append(exc)

        for dp, dns, fns in os.walk(entry, topdown=True, followlinks=False,
                                    onerror=_walk_error):
            dp_p = pathlib.Path(dp)
            for name in list(dns):
                q = dp_p / name
                try:
                    qst = os.lstat(q)
                except OSError as exc:
                    return files, total, latest, f"无法读取目录项元数据：{type(exc).__name__}"
                if _is_link(q):
                    return files, total, latest, f"含链接/重解析点：{name}"
                if not stat.S_ISDIR(qst.st_mode):
                    return files, total, latest, f"含非目录条目：{name}"
                if qst.st_dev != entry_dev:
                    return files, total, latest, f"含跨文件系统/设备目录：{name}"
                try:
                    if not q.resolve().is_relative_to(entry_res):
                        return files, total, latest, f"含解析越界目录：{name}"
                except OSError:
                    return files, total, latest, f"无法解析目录：{name}"
                latest = max(latest, float(qst.st_mtime))
            for name in list(fns):
                q = dp_p / name
                try:
                    qst = os.lstat(q)
                except OSError as exc:
                    return files, total, latest, f"无法读取文件元数据：{type(exc).__name__}"
                if _is_link(q):
                    return files, total, latest, f"含链接/重解析点：{name}"
                if stat.S_ISREG(qst.st_mode):
                    if getattr(qst, "st_nlink", 1) != 1:
                        return files, total, latest, f"含多个硬链接：{name}"
                    files += 1
                    total += int(qst.st_size)
                    latest = max(latest, float(qst.st_mtime))
                else:
                    return files, total, latest, f"含非普通文件：{name}"
        if walk_errors:
            exc = walk_errors[0]
            return files, total, latest, f"无法遍历（{type(exc).__name__}: {exc}）"
        return files, total, latest, None
    except OSError as exc:
        return files, total, 0.0, f"无法确认（{type(exc).__name__}: {exc}）"


def _cleanup_trace_artifacts(repo: pathlib.Path, apply: bool
                             ) -> tuple[list[tuple[str, str, int, int]], list[str], dict]:
    """回收未被仍保留报告引用的 .iia_traces 直接子目录/文件。

    --apply 时：删除前重新扫描引用根，删除后再扫描一次并复核被引用项仍存在；
    任何引用根读取/解析错误、候选树含链接/越界/多硬链接、删除异常或复核失败
    都记为清理失败（非零退出 + 审计）。IIA_P1A_TRACE_DIR 当前指向的 trace 与
    名称内嵌 PID 仍存活的自动 trace 只跳过并报告，不视为删除失败；不再按 mtime
    给未引用 trace 宽限。.building 期间整批拒绝并失败。只读预览不删除任何东西。
    """
    actions: list[tuple[str, str, int, int]] = []
    failures: list[str] = []
    info: dict[str, Any] = {
        "checked": False, "mode": "apply" if apply else "preview", "aborted": "",
        "reference_files_scanned": 0, "reference_files_with_references": 0,
        "referenced_count": 0, "referenced_names": [], "kept_referenced": [],
        "protected_names": [], "active_skipped": [], "active_skipped_pids": {},
        "unsafe_skipped": [],
        "candidates": [], "deleted": [], "errors": [], "active_markers": [],
        "pre_delete_recheck": False, "post_delete_recheck": False,
    }
    base = repo / TRACE_DIRNAME
    if not os.path.lexists(base):
        info["checked"] = True
        return actions, failures, info
    info["checked"] = True
    if _is_link(base) or not base.is_dir():
        msg = f"trace 清理拒绝：{TRACE_DIRNAME} 是链接/重解析点或不是目录"
        failures.append(msg)
        info["errors"].append(msg)
        return actions, failures, info
    try:
        markers = _trace_active_markers(repo)
    except OSError as exc:
        msg = f"trace 清理拒绝：无法确认活动运行标记（{type(exc).__name__}: {exc}）"
        failures.append(msg)
        info["errors"].append(msg)
        return actions, failures, info
    if markers:
        info["active_markers"] = markers[:20]
        info["aborted"] = ("检测到报告构建中标记（.building）："
                           + ", ".join(markers[:3]) + "；本次跳过 trace 清理")
        msg = "trace 清理已跳过（活动保护）：" + info["aborted"]
        failures.append(msg)
        info["errors"].append(msg)
        return actions, failures, info
    try:
        children = {p.name: p for p in base.iterdir()}
    except OSError as exc:
        msg = f"trace 清理拒绝：无法列出 {TRACE_DIRNAME} → {type(exc).__name__}: {exc}"
        failures.append(msg)
        info["errors"].append(msg)
        return actions, failures, info
    children_before = set(children)

    def _refs_or_fail(tag: str) -> tuple[set[str] | None, dict | None]:
        refs, scan = _collect_trace_references(repo)
        info["reference_files_scanned"] = max(info["reference_files_scanned"],
                                              int(scan.get("files_scanned") or 0))
        info["reference_files_with_references"] = max(
            info["reference_files_with_references"],
            len(scan.get("files_with_references") or []))
        if scan.get("errors"):
            for err in scan["errors"]:
                msg = f"trace 引用扫描（{tag}）：{err}"
                failures.append(msg)
                info["errors"].append(msg)
            return None, scan
        info["referenced_count"] = len(refs)
        info["referenced_names"] = sorted(refs)
        return refs, scan

    refs, _scan = _refs_or_fail("删除前")
    if refs is None:
        return actions, failures, info
    protected = _trace_env_protected_names(repo, base)
    info["kept_referenced"] = sorted(n for n in refs if n in children)
    info["protected_names"] = sorted(n for n in protected if n in children)
    candidates: list[tuple[str, pathlib.Path, int, int]] = []
    for name in sorted(children):
        entry = children[name]
        if name in refs or name in protected:
            continue
        # 自动生成的 trace 名内嵌创建进程 PID：该进程仍存活时视为活动工件，跳过；
        # 进程已退出则按普通未引用候选继续核验/清理。无法确认存活时保守跳过。
        pid = _trace_pid_from_name(name)
        if pid is not None:
            try:
                pid_alive = _trace_pid_alive(pid)
            except Exception:  # noqa: BLE001 - 存活判断异常时不删除
                pid_alive = True
            if pid_alive:
                info["active_skipped"].append(name)
                info["active_skipped_pids"][name] = pid
                continue
        if _is_link(entry):
            reason = "是链接/重解析点"
            msg = f"未引用trace: 拒绝 {name} → {reason}"
            failures.append(msg)
            info["errors"].append(msg)
            info["unsafe_skipped"].append(name)
            continue
        try:
            st = os.lstat(entry)
        except OSError as exc:
            reason = f"无法读取元数据（{type(exc).__name__}: {exc}）"
            msg = f"未引用trace: 拒绝 {name} → {reason}"
            failures.append(msg)
            info["errors"].append(msg)
            info["unsafe_skipped"].append(name)
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
            reason = "不是普通文件或目录"
            msg = f"未引用trace: 拒绝 {name} → {reason}"
            failures.append(msg)
            info["errors"].append(msg)
            info["unsafe_skipped"].append(name)
            continue
        files, total, _latest, reason = _inspect_trace_entry(base, entry)
        if reason:
            msg = f"未引用trace: 拒绝 {name} → {reason}"
            failures.append(msg)
            info["errors"].append(msg)
            info["unsafe_skipped"].append(name)
            continue
        candidates.append((name, entry, files, total))
    info["candidates"] = [x[0] for x in candidates]
    if not apply:
        actions.extend(("未引用trace", f"{TRACE_DIRNAME}/{name}", files, total)
                       for name, _entry, files, total in candidates)
        return actions, failures, info

    # 删除前再次计算引用根：候选安全核验可能耗时，期间新写入的报告不得被误删。
    if candidates:
        refs_late, _scan_late = _refs_or_fail("删除前复核")
        if refs_late is None:
            return actions, failures, info
        info["pre_delete_recheck"] = True
        still: list[tuple[str, pathlib.Path, int, int]] = []
        newly_ref: set[str] = set()
        for item in candidates:
            if item[0] in refs_late:
                newly_ref.add(item[0])
            else:
                still.append(item)
        candidates = still
        refs = refs_late
        info["kept_referenced"] = sorted(n for n in refs if n in children)
        info["candidates"] = [x[0] for x in candidates]
        if newly_ref:
            info["newly_referenced_skipped"] = sorted(newly_ref)

    deleted_files = 0
    deleted_bytes = 0
    for name, entry, files, total in candidates:
        rel = f"{TRACE_DIRNAME}/{name}"
        try:
            # 删除前最后一道形态检查；完整树已在上面核验，这里拒绝竞态新增链接。
            if not os.path.lexists(entry):
                continue
            if _is_link(entry):
                raise OSError("删除前变成链接/重解析点")
            st_now = os.lstat(entry)
            if not (stat.S_ISREG(st_now.st_mode) or stat.S_ISDIR(st_now.st_mode)):
                raise OSError("删除前变成非普通文件/目录")
            if stat.S_ISDIR(st_now.st_mode):
                shutil.rmtree(entry, onerror=_onerror)
            else:
                if not os.access(entry, os.W_OK):
                    os.chmod(entry, stat.S_IWRITE)
                entry.unlink()
        except Exception as exc:  # noqa: BLE001
            msg = f"未引用trace: 删除失败 {rel} → {type(exc).__name__}: {exc}"
            failures.append(msg)
            info["errors"].append(msg)
            continue
        actions.append(("未引用trace", rel, files, total))
        info["deleted"].append(name)
        info["candidates"] = [x for x in info["candidates"] if x != name]
        deleted_files += files
        deleted_bytes += total
    if info["deleted"]:
        info["post_delete_recheck"] = True
        refs_after, _scan_after = _refs_or_fail("删除后复核")
        if refs_after is not None:
            info["post_delete_recheck_ok"] = True
            deleted_names = set(info["deleted"])
            hit = sorted(refs_after & deleted_names)
            if hit:
                msg = ("trace 清理后复核失败：已删除 trace 出现在新的引用根中："
                       + ", ".join(hit))
                failures.append(msg)
                info["errors"].append(msg)
            missing = sorted(n for n in (refs | refs_after)
                             if n in children_before and not os.path.lexists(base / n))
            if missing:
                msg = "trace 清理后复核失败：仍被引用的 trace 不存在：" + ", ".join(missing)
                failures.append(msg)
                info["errors"].append(msg)
            if hit or missing:
                info["post_delete_recheck_ok"] = False
            info["referenced_after_count"] = len(refs_after)
            info["kept_referenced_after"] = sorted(n for n in refs_after if n in children_before
                                                  and os.path.lexists(base / n))
            info["kept_referenced"] = sorted(n for n in refs_after
                                             if os.path.lexists(base / n))
        else:
            info["post_delete_recheck_ok"] = False
    info["deleted_files"] = deleted_files
    info["deleted_bytes"] = deleted_bytes
    return actions, failures, info


def _cleanup_generations(repo: pathlib.Path, apply: bool):
    """清理仓库父目录 .iia_generations 下已退役的只读临时快照。

    仅处理 24 小时前创建、合法日期命名、无链接的目录；仓库内任一
    .building 标记存在时整体跳过，避免删除正在签发的快照。
    """
    actions: list[tuple[str, str, int, int]] = []
    failures: list[str] = []
    gens_root = repo.resolve().parent / ".iia_generations"
    if not gens_root.is_dir() or _is_link(gens_root):
        return actions, failures
    if any(repo.rglob(".building")):
        failures.append("旧 generation 快照: 存在 .building 构建中标记，整体跳过")
        return actions, failures
    now = dt.datetime.now().timestamp()
    for g in sorted(gens_root.iterdir()):
        if not g.is_dir():
            continue
        if not re.match(r"^\d{8}-[0-9a-f]+-\d{14}-", g.name):
            failures.append(f"旧 generation 快照: 未识别目录名，保留 {g.name}")
            continue
        if _is_link(g):
            failures.append(f"旧 generation 快照: 拒绝 symlink/junction {g.name}")
            continue
        try:
            if now - g.stat().st_mtime < 24 * 3600:
                continue
            n, sz = _size(g)
            if apply:
                shutil.rmtree(g, onerror=_onerror)
            actions.append(("旧 generation 快照", str(g.relative_to(gens_root.parent)).replace("\\", "/"), n, sz))
        except Exception as exc:  # noqa: BLE001
            failures.append(f"旧 generation 快照: {g.name} → {type(exc).__name__}: {exc}")
    return actions, failures


def _collect(repo: pathlib.Path, hygiene: dict | None, apply: bool, purge_conflicts: bool,
             trace_report: dict | None = None):
    """返回 (actions, failures, cache_rc, cache_out, keep_days)。actions=[(类别, 相对路径, 文件数, 字节数)]。"""
    actions: list[tuple[str, str, int, int]] = []
    failures: list[str] = []

    def act(kind: str, target: pathlib.Path) -> None:
        try:
            if _is_link(target):
                failures.append(f"{kind}: 拒绝 symlink/junction {target}")
                return
            if not target.exists():
                return
            if not _inside(repo, target):
                failures.append(f"{kind}: 越界 {target}")
                return
            n, sz = _size(target)
            if apply:
                if target.is_dir():
                    shutil.rmtree(target, onerror=_onerror)
                else:
                    os.chmod(target, stat.S_IWRITE) if not os.access(target, os.W_OK) else None
                    target.unlink()
            actions.append((kind, str(target.relative_to(repo)).replace("\\", "/"), n, sz))
        except Exception as e:  # noqa: BLE001
            failures.append(f"{kind}: {target.relative_to(repo)} → {type(e).__name__}: {e}")

    # 1) 官方缓存治理
    cache_rc, cache_out = _run_official(repo, ["cache_gc.py"] + (["--apply"] if apply else []))

    # 2) 报告：官方 hygiene 认定
    today = dt.date.today().strftime("%Y%m%d")
    drop_days: dict[str, str] = {}
    keep_days: set[str] = set()
    _atlas_anchor_cache: dict = {}
    if hygiene:
        if hygiene.get("cleanup_allowed") is not True or hygiene.get("cleanup_blockers"):
            # v47x：cleanup_allowed 缺失/非 True/False 一律 fail-closed；
            # 阻断时 old/obsolete/single 三类候选全部清空，一个报告组也不删。
            reasons = "; ".join(str(x) for x in (hygiene.get("cleanup_blockers") or []))[:300]
            failures.append("清理已阻止（锚/完整性/构建状态不安全）：" + (reasons or "cleanup_allowed!=true"))
            hygiene = {**hygiene, "cleanup_allowed": False, "old_groups": [], "obsolete_groups": [],
                       "single_obsolete_groups": []}
        latest = hygiene.get("latest_group") or ""
        if latest:
            keep_days.add(latest)
        _drop_sources = [("旧报告组", hygiene.get("old_groups", []))]
        if hygiene.get("latest_group") and hygiene.get("complete_groups"):
            _drop_sources.append(("旧版本漂移报告组", hygiene.get("obsolete_groups", [])))
        for _reason, _days in _drop_sources:
            for day in _days:
                if DATE_RE.match(day):
                    if day != latest:
                        drop_days[day] = _reason
                elif day.lower().endswith(".html") and _reason == "旧报告组":
                    act("旧报告(单文件)", repo / "reports" / day)
        # v428：未封存/不完整的旧目录可能仍包含唯一有效报告或证据；
        # 不再仅凭“不完整”警告自动删除，只对 hygiene 确认的旧完整组清理。
        # 当日不完整组保留；最新完整组保留
        for day, kind in sorted(drop_days.items()):
            if day == latest:
                continue
            # v487：删前轻量复验（封签/哈希/离线锚；不重放旧 oracle）；失败则保留。
            try:
                import report_verify as _rv
                _out = repo / "reports_atlas" / day
                if (_out / "seal.json").is_file():
                    _vdf = _rv.verify_sealed_light(repo, _out, online_anchor=False,
                                                   anchor_cache=_atlas_anchor_cache)
                    _ast = str(_vdf.get("anchor_state") or "unavailable")
                    if not (_vdf.get("ok") and _vdf.get("integrity_ok")
                            and _ast in ("anchored", "unanchored")):
                        failures.append(f"{kind}: 删前轻量复验未通过，保留 {day}")
                        continue
                else:
                    failures.append(f"{kind}: 缺少 seal，拒绝删除 {day}")
                    continue
            except Exception as _vf_exc:  # noqa: BLE001
                failures.append(f"{kind}: 删前复验异常，保留 {day} → {type(_vf_exc).__name__}")
                continue
            for d in REPORT_DIRS:
                act(kind, repo / d / day)
        # v47x: single-index obsolete groups. 仅 cleanup_allowed=True 时处理；
        # 候选必须逐级无链接、早于已复验的最新组，且删前重新完整 verify。
        if hygiene.get("cleanup_allowed") is True:
            single_latest = hygiene.get("single_latest")
            single_groups = hygiene.get("single_groups")
            rels = hygiene.get("single_obsolete_groups")
            if (not isinstance(single_latest, dict) or not isinstance(single_groups, list)
                    or not isinstance(rels, list)):
                failures.append("单指数清理清单不完整（single_latest/single_groups/single_obsolete_groups），已跳过")
                rels = []
                single_latest, single_groups = {}, []
            validated: list[tuple[str, pathlib.Path]] = []
            single_rejected = False
            latest_ok: dict[str, bool] = {}

            def _verify_fresh(target: pathlib.Path) -> tuple[dict | None, str]:
                try:
                    import report_verify as _rv
                    return _rv.verify_single_report_light(
                        pathlib.Path(repo).resolve(), target, online_anchor=False,
                        anchor_cache=_atlas_anchor_cache), ""
                except Exception as exc:  # noqa: BLE001
                    return None, f"{type(exc).__name__}: {exc}"

            def _latest_verified(key: str, latest_day: str) -> bool:
                cached = latest_ok.get(key)
                if cached is not None:
                    return cached
                latest_rel = f"{key}/{latest_day}"
                latest_target, latest_reason = _single_target_checked(repo, latest_rel)
                good = False
                if latest_target is None:
                    failures.append(f"最新单指数报告组核验失败：{latest_rel} → {latest_reason}")
                elif latest_rel not in single_groups:
                    failures.append(f"最新单指数报告组不在已验封存组：{latest_rel}")
                else:
                    vd, verr = _verify_fresh(latest_target)
                    astate = str((vd or {}).get("anchor_state") or "unavailable")
                    good = bool(
                        vd and vd.get("ok") and vd.get("integrity_ok")
                        and astate in ("anchored", "unanchored")
                        and vd.get("delivery_state") in ("sealed_anchored", "sealed_unanchored"))
                    if not good:
                        failures.append(f"最新单指数报告组删前复验未通过：{latest_rel}"
                                        + (f"（{verr}）" if verr else ""))
                latest_ok[key] = good
                return good

            for rel in rels:
                if not isinstance(rel, str):
                    failures.append(f"旧单指数报告组: 候选类型非法 {rel!r}")
                    single_rejected = True
                    continue
            for rel in sorted({x for x in rels if isinstance(x, str)}):
                target, reason = _single_target_checked(repo, rel)
                if target is None:
                    failures.append(f"旧单指数报告组: 已拒绝 {rel} → {reason}")
                    single_rejected = True
                    continue
                parts = rel.split("/")
                key = f"{parts[0]}/{parts[1]}"
                latest_day = single_latest.get(key)
                if (not isinstance(latest_day, str) or not DATE_RE.match(latest_day)
                        or parts[2] >= latest_day):
                    failures.append(f"旧单指数报告组: {rel} 不是早于最新有效组的候选，拒绝删除")
                    single_rejected = True
                    continue
                if not _latest_verified(key, latest_day):
                    single_rejected = True
                    continue
                vd, verr = _verify_fresh(target)
                astate = str((vd or {}).get("anchor_state") or "unavailable")
                drift_only = bool((vd or {}).get("version_drift_only")
                                  and (vd or {}).get("content_integrity_ok"))
                complete = bool(
                    vd and vd.get("ok") and vd.get("integrity_ok")
                    and astate in ("anchored", "unanchored")
                    and vd.get("delivery_state") in ("sealed_anchored", "sealed_unanchored"))
                sealed_drift = bool(drift_only and astate in ("anchored", "unanchored")
                                    and (target / "seal.json").is_file())
                listed_complete = rel in single_groups
                if not ((complete and listed_complete) or (sealed_drift and not complete)):
                    failures.append(f"旧单指数报告组: 删前复验未通过，拒绝删除 {rel}"
                                    + (f"（{verr}）" if verr else ""))
                    single_rejected = True
                    continue
                validated.append((rel, target))

            if single_rejected:
                failures.append("单指数旧组清理已整体跳过（存在未通过复验/链接/非最新候选）")
            else:
                for rel, target in validated:
                    again, reason = _single_target_checked(repo, rel)
                    if again is None:
                        failures.append(f"旧单指数报告组: 删除前二次核验失败 {rel} → {reason}")
                        continue
                    act("旧单指数报告组", again)

    # 3) .iia_traces：报告清理完成后，按仍保留的报告 + 根授权文件重新扫描引用，
    #    回收不再被引用的历史 trace。本轮删除的旧报告不再继续保护其独占引用的
    #    trace（同轮回收）；删前复验失败而保留的报告仍在引用根内，其 trace 继续
    #    受保护。预览不删除报告，按当前引用根列出候选。trace 清理异常不能掩盖，
    #    也不能中断审计落盘。
    try:
        trace_actions, trace_failures, trace_info = _cleanup_trace_artifacts(repo, apply)
    except Exception as exc:  # noqa: BLE001
        msg = f"trace 清理异常：{type(exc).__name__}: {exc}"
        trace_actions = []
        trace_failures = [msg]
        trace_info = {"checked": False, "mode": "apply" if apply else "preview",
                      "errors": [msg]}
    actions.extend(trace_actions)
    failures.extend(trace_failures)
    if trace_report is not None:
        trace_report.clear()
        trace_report.update(trace_info)

    # 3b) 旧 generation 只读临时快照（仓库父目录）；不属于旧报告证据。
    gen_actions, gen_failures = _cleanup_generations(repo, apply)
    actions.extend(gen_actions)
    failures.extend(gen_failures)

    # 3c) v498 内容寻址证据仓：删除不再被任何保留报告清单引用的对象。
    #     构建中（仓库内存在 .building）整体跳过，避免误删正在签发的证据。
    try:
        store = repo / ".iia_evidence"
        if store.is_dir():
            if any(repo.rglob(".building")):
                failures.append("证据仓清理: 存在 .building 构建中标记，整体跳过")
            else:
                referenced: set[str] = set()
                manifest_paths = list(repo.glob("reports_atlas/*/generation_manifest.json"))
                manifest_paths += list(repo.glob("reports_single/*/*/*/generation_manifest.json"))
                for mp in manifest_paths:
                    try:
                        mo = json.loads(mp.read_text(encoding="utf-8"))
                        for a in mo.get("artifacts") or []:
                            rel = str(a.get("path") or "") if isinstance(a, dict) else ""
                            if rel.startswith(".iia_evidence/"):
                                referenced.add(rel)
                    except Exception:  # noqa: BLE001
                        failures.append(f"证据仓清理: 清单不可读，保留全部证据 {mp.relative_to(repo)}")
                        referenced = None  # type: ignore[assignment]
                        break
                if referenced is not None:
                    for p in sorted(store.rglob("*")):
                        if p.is_file() and not _is_link(p):
                            rel = p.relative_to(repo).as_posix()
                            if rel not in referenced:
                                act("未引用证据包", p)
    except Exception as exc:  # noqa: BLE001
        failures.append(f"证据仓清理异常：{type(exc).__name__}: {exc}")

    # 4) 根目录日志
    for f in sorted(repo.glob("*.log")):
        if f.is_file():
            act("日志", f)

    # 5) __pycache__ / *.pyc
    pycache_dirs: list[pathlib.Path] = []
    pyc_files: list[pathlib.Path] = []
    for dp, dns, fns in os.walk(repo, topdown=True, followlinks=False):
        dns[:] = [d for d in dns if not _is_link(pathlib.Path(dp) / d)]
        if "__pycache__" in dns:
            pycache_dirs.append(pathlib.Path(dp) / "__pycache__")
            dns.remove("__pycache__")
        for fn in fns:
            if fn.endswith(".pyc"):
                pyc_files.append(pathlib.Path(dp) / fn)
    for d in sorted(pycache_dirs):
        act("字节码缓存", d)
    for f in sorted(pyc_files):
        act("字节码缓存", f)

    # 6) pytest 等临时目录（根目录）
    for child in sorted(repo.iterdir()):
        name = child.name
        if not child.is_dir():
            continue
        if name in TEMP_EXACT or name.startswith(TEMP_PREFIX):
            act("测试临时目录", child)

    # 7) 同步冲突备份：可能是本地改动被远端覆盖前的唯一回滚副本 → 默认永不自动删，
    #    只有用户明确要求时才带 --purge-conflicts 处置。
    if purge_conflicts:
        act("同步冲突备份", repo / CONFLICT_DIR)

    return actions, failures, cache_rc, cache_out, keep_days


def _extras_scan(repo: pathlib.Path, keep_days: set[str]):
    """用官方 .iia_sync.json 的远端文件表核对本地；返回 (保留的额外文件统计, 未识别列表)。"""
    state_file = repo / ".iia_sync.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8-sig"))
        remote = set((state.get("files") or {}).keys())
    except Exception:  # noqa: BLE001
        return None, []
    if not remote:
        return None, []
    known = collections.defaultdict(lambda: [0, 0])
    unknown: list[str] = []
    for dp, dns, fns in os.walk(repo, followlinks=False):
        dns[:] = [d for d in dns if not _is_link(pathlib.Path(dp) / d)]
        for fn in fns:
            p = pathlib.Path(dp) / fn
            rel = str(p.relative_to(repo)).replace("\\", "/")
            if rel in remote:
                continue
            try:
                sz = p.stat().st_size
            except OSError:
                sz = 0
            parts = rel.split("/")
            top = parts[0]
            ok = False
            if top == "cache":
                ck = _cache_kind(tuple(parts[1:]))
                if ck:
                    ok = True
                    key = f"cache（官方结构可识别：{ck}；未逐文件哈希认证）"
            elif top in REPORT_DIRS and len(parts) == 3 and DATE_RE.match(parts[1]):
                # 只认证：清理后仍在 keep_days（最新完整组/当日进行中）内的官方预期文件名
                if parts[1] in keep_days and _expected_report(top, parts[1], parts[2]):
                    ok = True
                    key = f"{top}（最新完整组/当日进行中；官方预期文件名）"
            elif top == CONFLICT_DIR and len(parts) >= 2:
                ok = True
                key = "_sync_conflicts（可能是唯一回滚副本：不自动删，待人工确认）"
            elif top in (".secrets", "_secrets"):
                ok = True
                key = "受保护的用户/凭据文件"
            elif len(parts) == 1 and (top in PROTECTED_EXACT or any(fnmatch.fnmatch(top, g) for g in PROTECTED_GLOBS)):
                ok = True
                if top == ".iia_sync.json":
                    key = ".iia_sync.json（官方同步标记）"
                elif top == "holdings.json":
                    key = "holdings.json（用户持仓，敏感，仅保留不读取）"
                else:
                    key = "受保护的用户/凭据文件"
            if ok:
                known[key][0] += 1
                known[key][1] += sz
            else:
                unknown.append(rel)
    return known, unknown


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="指数投资分析：本地过期/无效残留清理")
    ap.add_argument("--apply", action="store_true", help="真正删除（默认只读预览）")
    ap.add_argument("--purge-conflicts", action="store_true",
                    help="同时删除 _sync_conflicts/ 恢复备份（危险：仅在用户明确确认后使用）")
    ap.add_argument("--trigger", default="manual", help=argparse.SUPPRESS)
    ap.add_argument("--repo", default=str(DEFAULT_REPO), help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    repo = pathlib.Path(a.repo).resolve()
    if not (repo / "VERSION").is_file() or not (repo / "cache_gc.py").is_file():
        print(f"✗ 不是有效的 index-investment-analysis 目录：{repo}")
        return 2
    mode = "执行清理" if a.apply else "只读预览（加 --apply 才删除）"
    version = (repo / "VERSION").read_text(encoding="utf-8").strip()
    print(f"iia_cleanup · v{version} · {mode}")
    print(f"仓库：{repo}")

    # M-07：cache / cache/.gc 为链接时入口级整次拒绝——不清理任何残留（包括
    # 仓库内其它合法旧日志/字节码），不建锁、不写审计（与 auto_cleanup 一致）。
    gc_reason = _gc_unsafe_reason(repo)
    if gc_reason is not None:
        print(f"✗ 拒绝清理：{gc_reason}（cache/.gc 不安全）；未做任何清理、未建锁、未写审计")
        print("\n结果：有 1 项失败（不能视为清理完成）")
        return 1
    fixed_reason = _gc_fixed_files_unsafe_reason(repo)
    if fixed_reason is not None:
        print(f"✗ 拒绝清理：固定审计/锁文件不安全（{fixed_reason}）；未做任何清理、未建锁、未写审计")
        print("\n结果：有 1 项失败（不能视为清理完成）")
        return 1

    hygiene, herr = _hygiene(repo)
    if herr:
        print(f"⚠ {herr}（本次跳过旧报告清理）")

    trace_report: dict = {}
    actions, failures, cache_rc, cache_out, keep_days = _collect(
        repo, hygiene, a.apply, a.purge_conflicts, trace_report=trace_report)
    if herr:
        failures.insert(0, f"hygiene 失败（已跳过旧报告清理）：{herr}")
    print("\n[1] 官方 cache_gc.py " + ("--apply" if a.apply else "只读巡检"))
    for line in cache_out.splitlines():
        s = line.strip()
        if s and any(tok in s for tok in ("当前大小", "[tmp]", "[mirror]", "[derived]", "预计清扫后",
                                          "清扫完成", "删除 ", "审计清单", "只读巡检", "已低于", "主缓存",
                                          "镜像（", "派生缓存（", "写入残留", "[!]")):
            print("   " + s)
    if cache_rc not in (0,):
        failures.append(f"cache_gc.py 退出码 {cache_rc}")
    cache_warnings = [ln.strip() for ln in cache_out.splitlines()
                      if "[!]" in ln or "回收失败" in ln or "审计清单写入失败" in ln]
    for w in cache_warnings:
        failures.append("cache_gc 警告：" + w)
    if a.apply and "清扫完成" not in cache_out:
        failures.append("cache_gc.py 未报告“清扫完成”")
    if (not a.apply) and "只读巡检" not in cache_out:
        failures.append("cache_gc.py 只读巡检输出异常")

    print("\n[2] 其它过期/无效残留")
    g = collections.defaultdict(list)
    for kind, rel, n, sz in actions:
        g[kind].append((rel, n, sz))
    if not actions:
        print("   （没有需要清理的项）")
    if (repo / CONFLICT_DIR).exists() and not a.purge_conflicts:
        print("   [人工确认] _sync_conflicts/ 存在：可能是唯一回滚副本，默认不自动删；"
              "确需清除请由用户明确同意后加 --purge-conflicts")
    verb = "已删除" if a.apply else "将删除"
    for kind in ("旧报告组", "不完整旧报告组", "旧报告(单文件)", "未引用trace", "日志",
                 "字节码缓存", "测试临时目录", "同步冲突备份"):
        if kind not in g:
            continue
        items = g[kind]
        nb = sum(x[2] for x in items)
        nf = sum(x[1] for x in items)
        print(f"   {verb} {kind}: {len(items)} 项 / {nf} 个文件 / {nb / 1048576:.2f} MB")
        for rel, n, sz in items[:12]:
            print(f"      - {rel}")
        if len(items) > 12:
            print(f"      … 其余 {len(items) - 12} 项")
    if trace_report:
        t = trace_report
        if not t.get("checked"):
            print("   [trace] 未执行")
        elif t.get("aborted"):
            print(f"   [trace] 已跳过：{t['aborted']}")
        else:
            print(f"   [trace] 引用根扫描 {t.get('reference_files_scanned', 0)} 个文件，"
                  f"引用 {t.get('referenced_count', 0)} 个 trace；"
                  f"保留被引用 {len(t.get('kept_referenced') or [])} 个")
            protected = t.get("protected_names") or []
            if protected:
                shown = ", ".join(protected[:8])
                print(f"   [trace] IIA_P1A_TRACE_DIR 活动目录保护保留：{shown}"
                      + (f" … 共 {len(protected)} 个" if len(protected) > 8 else ""))
            active = t.get("active_skipped") or []
            if active:
                shown = ", ".join(active[:8])
                print(f"   [trace][活动进程] 名称内嵌 PID 仍存活，跳过 {len(active)} 项：{shown}"
                      + (" …" if len(active) > 8 else ""))
            unsafe = t.get("unsafe_skipped") or []
            if unsafe:
                print(f"   [trace][拒绝] 含链接/越界/无法确认，跳过 {len(unsafe)} 项（详见失败项）")
            newly = t.get("newly_referenced_skipped") or []
            if newly:
                print(f"   [trace][删除前复核] 新增引用，改保留：{', '.join(newly[:8])}")
            if a.apply:
                if t.get("post_delete_recheck"):
                    print("   [trace] 删除后引用复核：已执行"
                          + ("" if t.get("post_delete_recheck_ok", True) else "（失败，详见失败项）"))
                else:
                    print("   [trace] 删除后引用复核：无需执行")

    known, unknown = _extras_scan(repo, keep_days)
    if known is not None:
        print("\n[3] 对照 .iia_sync.json 上次同步清单：Gitee main 没有、本地保留的文件")
        for k in sorted(known):
            n, sz = known[k]
            print(f"   {sz / 1048576:8.2f} MB  {n:5d} 个  {k}")
        if unknown:
            print(f"\n⚠ 未识别/未认证的本地额外文件 {len(unknown)} 个（不自动删，需人工确认）：")
            for rel in unknown[:30]:
                print("   ? " + rel)
            if len(unknown) > 30:
                print(f"   … 其余 {len(unknown) - 30} 个")
        else:
            print("   未识别/未认证的额外文件：0 个")
    else:
        print("\n[3] 无法读取 .iia_sync.json 上次同步清单，跳过额外文件核对（清单不是 Gitee 实时真值）")

    if a.apply and repo == DEFAULT_REPO.resolve():
        record = {
            "schema": 1,
            "ts": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "trigger": a.trigger,
            "pid": os.getpid(),
            "version": version,
            "cache_rc": cache_rc,
            "actions": [{"kind": k, "path": rel, "files": n, "bytes": sz} for k, rel, n, sz in actions],
            "failures": failures,
            "unknown": unknown,
            "trace_cleanup": trace_report,
        }
        try:
            gc_reason = _gc_unsafe_reason(repo)
            if gc_reason is not None:
                raise OSError(f"拒绝写审计：{gc_reason}")
            log_path = audit_log_path(repo)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with _open_fixed_regular(log_path, append=True) as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"\n审计记录：{log_path}（追加 1 条）")
        except OSError as e:
            failures.append(f"审计记录写入失败：{type(e).__name__}: {e}")

    print("\n结果：" + ("有 %d 项失败（不能视为清理完成）" % len(failures) if failures else ("清理完成" if a.apply else "预览完成，未改动任何文件")))
    for f in failures:
        print("   ✗ " + f)
    return 1 if failures else 0


def _auto_disabled_reason() -> str:
    if os.environ.get("IIA_NO_AUTO_CLEANUP", "").strip().lower() not in ("", "0", "false", "no", "off"):
        return "IIA_NO_AUTO_CLEANUP"
    if os.environ.get("IIA_IN_SELFCHECK") == "1":
        return "selfcheck 回归环境：避免测试清真实仓库"
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return "pytest 环境：避免测试清真实仓库"
    return ""


def auto_cleanup(trigger: str = "auto", *, repo: str | os.PathLike | None = None,
                 force: bool = False) -> dict:
    """代码级入口收尾用：执行一次真正的清理，返回结构化结果，绝不向外抛异常。

    force=True 仅用于隔离测试；正常入口不要传。返回 ok=False 时调用方必须让命令非零退出。
    """
    if not force:
        why = _auto_disabled_reason()
        if why:
            return {"ok": True, "skipped": True, "reason": why, "rc": 0, "trigger": trigger,
                    "summary": [], "output": ""}
    target = str(pathlib.Path(repo).resolve()) if repo is not None else str(DEFAULT_REPO.resolve())
    target_path = pathlib.Path(target)
    gc_reason = _gc_unsafe_reason(target_path)
    if gc_reason is not None:
        msg = f"拒绝清理/不建锁不写审计：{gc_reason}"
        return {"ok": False, "skipped": False, "rc": 1, "trigger": trigger,
                "audit_written": False, "summary": ["✗ " + msg],
                "output": "✗ " + msg + "\n"}
    fixed_reason = _gc_fixed_files_unsafe_reason(target_path)
    if fixed_reason is not None:
        msg = f"拒绝清理/不建锁不写审计：固定文件不安全（{fixed_reason}）"
        return {"ok": False, "skipped": False, "rc": 1, "trigger": trigger,
                "audit_written": False, "summary": ["✗ " + msg],
                "output": "✗ " + msg + "\n"}
    lock = _acquire_lock(target_path)
    if lock is None:
        return {"ok": True, "skipped": True, "reason": "另一个清理进程正在运行", "rc": 0,
                "trigger": trigger, "summary": [], "output": ""}
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = main(["--apply", "--repo", target, "--trigger", str(trigger)])
    except BaseException as e:  # noqa: BLE001 - 清理失败不能掩盖也不能炸掉主流程
        rc = 1
        buf.write(f"\n✗ 自动清理异常：{type(e).__name__}: {e}\n")
    finally:
        _release_lock(lock)
    out = buf.getvalue()
    summary = []
    for line in out.splitlines():
        s = line.strip()
        if s.startswith(("清扫完成", "已删除 ", "审计记录：", "结果：", "⚠", "✗", "[人工确认]", "?")):
            summary.append(s)
    return {"ok": rc == 0, "skipped": False, "rc": rc, "trigger": trigger,
            "summary": summary, "output": out}


def report_auto(result: dict, print_fn=print) -> None:
    """把一次 auto_cleanup 的结果打到官方入口终端：只报摘要与失败，不刷整张核对表。"""
    if result.get("skipped"):
        return
    head = "本地清理（%s）" % result.get("trigger", "auto")
    if result.get("ok"):
        notes = [s for s in result.get("summary", []) if s.startswith(("⚠", "?", "[人工确认]"))]
        print_fn(f"  ✓ {head}：清理完成" + ("（有需人工确认的提示）" if notes else ""))
        for s in result.get("summary", []):
            if s.startswith(("已删除 ", "清扫完成", "审计记录：", "⚠", "?", "[人工确认]")):
                print_fn("    " + s)
    else:
        tail = ("本次未执行清理、未写审计，请处理下列项"
                if result.get("audit_written") is False
                else "失败已写审计，请处理下列项")
        print_fn(f"  ⚠ {head}：未完成（退出码 {result.get('rc', 1)}），主流程结果不受影响；{tail}")
        for s in result.get("summary", []):
            if s.startswith(("✗", "⚠", "结果：")):
                print_fn("    " + s)


def _acquire_lock(repo: pathlib.Path):
    """跨进程非阻塞排他锁：并发入口只有一个真正清理，其余跳过并等下一个事件。"""
    try:
        gc_reason = _gc_unsafe_reason(repo)
        if gc_reason is not None:
            return None
        gc = repo / "cache" / ".gc"
        gc.mkdir(parents=True, exist_ok=True)
        if _is_link(gc) or not _inside(repo, gc):
            return None
        lock_path = gc / "cleanup.lock"
        fh = _open_fixed_regular(lock_path, append=False)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
        fh.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except Exception:  # noqa: BLE001 - 已被占用或无法锁：本次不清理
        try:
            fh.close()  # type: ignore[possibly-undefined]
        except Exception:  # noqa: BLE001
            pass
        return None


def _release_lock(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001
        pass
    try:
        fh.close()
    except Exception:  # noqa: BLE001
        pass


def _stderr(msg: str) -> None:
    try:
        print(msg, file=sys.stderr, flush=True)
    except Exception:  # noqa: BLE001
        pass


def run_guarded_cli(trigger: str, main_fn, *, cleanup_before: bool = True) -> int:
    """官方分析/查询入口的统一壳（v487）。

    v487 职责收口：分析入口不再隐式执行本地清理或全仓 hygiene。
    清理只能由显式维护命令 ``python iia_cleanup.py --apply`` 执行。
    ``trigger`` 与 ``cleanup_before`` 仅为旧调用点兼容保留，不触发任何删除。
    """
    _ = (trigger, cleanup_before)
    return main_fn()


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
