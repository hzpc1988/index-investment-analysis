#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""version_consistency.py —— 版本/文档/代码一致性闸门。

解决的问题：
  1. VERSION / manifest / SKILL / 架构方案 / 论证记录 必须同一个版本号；
  2. 文档内容必须对应 manifest.docs_sha256 指纹；
  3. 代码/文档/配置的当前树必须对应 `version_lock.json` 的指纹。

“更新”：release 时同步版本并重写 lock。
“回退”：必须同时回退 VERSION、manifest、方案/记录、代码和 lock；只回退其中一部分
会被 `--check` 立即拒绝——这是可检测的原子性，不是口头保证。

用法：
  python version_consistency.py --check
  python version_consistency.py --write     # 发布/回退后写锁
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
LOCK = BASE / "version_lock.json"

#: 交付文档（v78 起只算 **md 源文件**）。这是文档指纹的**唯一文件清单**，
#: ci_check / release / version_lock 都从这里取，不再各自复制一份。
DOC_FILES = (
    "指数投资分析Skill方案.md",
    "论证过程记录.md",
)


def docs_fingerprint(files: list[str] | None = None,
                     base: pathlib.Path | None = None) -> str | None:
    """交付文档当前工作区内容的合并 sha256；读不齐返回 None。

    指纹算法与文件清单只有这一份实现（原提交前校验脚本已随 Git 钩子一起删除）：
    manifest.docs_sha256、version_lock.docs_sha256、
    ci_check 的版本闸门与 release 的文档指纹记账全部调用本函数。

    文本按 CRLF→LF 归一化后入哈希（与 code_hash 的 `_hash_bytes` 同口径）：
    `.gitattributes` 要求 LF 入库；Windows 工具把工作副本写成 CRLF 时，
    按原始字节算会与干净检出不一致，造成假红。
    """
    h = hashlib.sha256()
    root = pathlib.Path(BASE if base is None else base)
    for name in (DOC_FILES if files is None else files):
        fp = root / name
        if not fp.is_file():
            return None
        h.update(name.encode("utf-8"))
        h.update(fp.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def recorded_fingerprint() -> str | None:
    """`manifest.json` 里记账的文档指纹（上一次成功发布时的值）；读不到返回 None。"""
    fp = BASE / "manifest.json"
    if not fp.is_file():
        return None
    try:
        m = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    v = m.get("docs_sha256") if isinstance(m, dict) else None
    return v if isinstance(v, str) and v else None


EXCLUDE_DIRS = {".git", "cache", "__pycache__", ".test_tmp", ".pytest_tmp",
                ".pytest_cache", "reports", "reports_screen", "reports_distribution",
                "reports_atlas", "_snapshots", "_sync_conflicts",
                "_secrets", ".secrets", ".ssh", ".aws", ".gnupg"}
#: 本地生成/不入库的 HTML（v78 起 `.gitignore`）与凭据类文件不参与代码树哈希：
#:   · HTML 由 sync.py 在发布/预检时本地构建，不入 git；若计入，发布机写出的锁
#:     在干净 clone（没有 HTML）上必然校验失败；
#:   · 凭据/同步状态永不提交，也不该让本机锁与远端/克隆树不一致或把秘密哈希带进锁。
EXCLUDE_FILES = {".gitee_credential", "version_lock.json",
                 "指数投资分析Skill方案.html", "论证过程记录.html"}
EXCLUDE_FILE_PATTERNS = ("gitee_credential.txt", "*_credential.txt", "*_credentials.txt",
                         "*.token", "*_token.txt", "lixinger_token.txt", ".env", ".env.*",
                         "*.key", "*.pem", "*.p12", "*.pfx")
#: R-01 残余（锁可复现性）：这些是被 `.gitignore` 忽略、只在本地出现的文件/目录，
#: 无 git 回落时必须显式排除，否则发布机有 `holdings.json` 时写出的锁在干净 clone
#: 上校验失败。有 git 时优先用 `git ls-files`（天然遵守 `.gitignore`）。
EXCLUDE_LOCAL_FILES = {".iia_sync.json", ".sync_state.json", "holdings.json",
                       ".DS_Store"}
EXCLUDE_DIR_PREFIXES = ("reports", "pytest-of-", "pytest-cache-files-")
EXCLUDE_SUFFIXES = {".pyc", ".log", ".parquet", ".tmp"}
_BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".parquet",
                    ".zip", ".gz", ".pdf", ".woff", ".woff2", ".pyc", ".pkl", ".pickle"}


def version() -> int:
    return int((BASE / "VERSION").read_text(encoding="utf-8").strip())


def carriers() -> dict[str, int | None]:
    out: dict[str, int | None] = {"VERSION": None}
    try:
        out["VERSION"] = version()
    except Exception:  # noqa: BLE001
        out["VERSION"] = None
    try:
        out["manifest"] = int(json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))["version"])
    except Exception:
        out["manifest"] = None
    try:
        m = re.search(r"(?m)^version:\s*(\d+)\s*$", (BASE / "SKILL.md").read_text(encoding="utf-8"))
        out["SKILL"] = int(m.group(1)) if m else None
    except Exception:
        out["SKILL"] = None
    for name, path, pat in (
        ("架构方案", BASE / "指数投资分析Skill方案.md", r"\*\*版本\s*(\d+)\*\*"),
        ("论证记录", BASE / "论证过程记录.md", r"\*\*版本\s*(\d+)\*\*"),
    ):
        try:
            m = re.search(pat, path.read_text(encoding="utf-8"))
            out[name] = int(m.group(1)) if m else None
        except Exception:
            out[name] = None
    return out


def _excluded_dir(part: str) -> bool:
    return part in EXCLUDE_DIRS or part.startswith(EXCLUDE_DIR_PREFIXES)


def _excluded_name(name: str) -> bool:
    if name in EXCLUDE_FILES or name in EXCLUDE_LOCAL_FILES:
        return True
    if any(fnmatch.fnmatchcase(name.lower(), pat) for pat in EXCLUDE_FILE_PATTERNS):
        return True
    # 低10：不再无条件排除所有点文件。已跟踪的仓库级点文件
    # （.tdrive.json / .gitignore / .gitattributes 等）
    # 属于可提交树，必须纳入 code_hash；本地凭据/临时点文件由上面显式清单排除。
    if pathlib.PurePosixPath(name).suffix.lower() in EXCLUDE_SUFFIXES:
        return True
    return False


def _hash_bytes(rel: str, data: bytes) -> bytes:
    """H-05：文本文件按 LF 归一化后入哈希。

    `.gitattributes` 规定文本以 LF 入库（`* text=auto eol=lf`）。Windows 上用户/工具
    写到工作树的 CRLF 文件，`git add` 后提交的是 LF blob；若锁按工作树原始 CRLF
    字节算，干净检出必然对不上。文本统一把 CRLF→LF 再哈希，与提交 blob 同口径。
    """
    ext = pathlib.PurePosixPath(rel).suffix.lower()
    if ext in _BINARY_SUFFIXES:
        return data
    return data.replace(b"\r\n", b"\n")


def _git_candidates() -> list[str] | None:
    """BASE 是独立 git 仓库顶层时，返回 git 的「可提交/可复现」文件集合。

    仅当 `--show-toplevel == BASE` 时启用：测试隔离副本常位于父仓库的忽略目录内，
    直接跑 git 会拿到空集/父仓库清单。无 git 或非仓库顶层返回 None 走 walk 回落。
    """
    try:
        top = subprocess.run(
            ["git", "-C", str(BASE), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if top.returncode != 0:
            return None
        if pathlib.Path(top.stdout.strip()).resolve() != pathlib.Path(BASE).resolve():
            return None
        r = subprocess.run(
            ["git", "-C", str(BASE), "ls-files", "-z", "--cached", "--others",
             "--exclude-standard"],
            capture_output=True)
        if r.returncode != 0:
            return None
        out = []
        for chunk in r.stdout.split(b"\0"):
            if not chunk:
                continue
            out.append(chunk.decode("utf-8"))
        return out
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _walk_candidates() -> list[str]:
    """无 git 回落：遍历目录并补齐 `.gitignore`/本地文件/临时目录排除。"""
    rs = None
    patterns = []
    try:
        import remote_sync as rs_mod
        rs = rs_mod
        patterns = rs_mod._read_gitignore(BASE)
    except Exception:  # noqa: BLE001
        rs = None
    out: list[str] = []
    for p in BASE.rglob("*"):
        try:
            if not p.is_file():
                continue
            rel_path = p.relative_to(BASE)
        except (OSError, ValueError):
            continue
        if any(_excluded_dir(part) for part in rel_path.parts[:-1]):
            continue
        if _excluded_name(p.name):
            continue
        rel = rel_path.as_posix()
        if rs is not None and patterns:
            try:
                if rs._gitignored(rel, patterns):
                    continue
            except Exception:  # noqa: BLE001
                pass
        out.append(rel)
    return out


def code_hash() -> str:
    """代码/文档树哈希（可复现集合）。

    R-01 残余：优先 `git ls-files -z --cached --others --exclude-standard`，
    完全尊重 `.gitignore`（holdings.json、根目录 *.parquet、测试临时目录等本地
    文件不再进入锁）；无 git 时回退到 walk + 同样的排除规则，Windows 无 git 仍可用。
    """
    rels = _git_candidates()
    if rels is None:
        rels = _walk_candidates()
    h = hashlib.sha256()
    base = pathlib.Path(BASE)
    for rel in sorted(set(rels)):
        rel_path = pathlib.PurePosixPath(rel)
        if any(_excluded_dir(part) for part in rel_path.parts[:-1]):
            continue
        if _excluded_name(rel_path.name):
            continue
        p = base / rel
        try:
            if not p.is_file():
                continue
            data = _hash_bytes(rel, p.read_bytes())
        except OSError:
            continue
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(data)
        h.update(b"\0")
    return h.hexdigest()


def docs_hash() -> str | None:
    try:
        return docs_fingerprint(DOC_FILES)
    except OSError:
        return None


def check() -> tuple[bool, list[str], dict]:
    msgs = []
    c = carriers()
    missing = [k for k, v in c.items() if v is None]
    vals = [v for v in c.values() if v is not None]
    if missing:
        msgs.append(f"版本载体缺失或无法解析：{missing}（{c}）")
    if len(set(vals)) > 1:
        msgs.append(f"版本载体不一致：{c}")
    mf = None
    try:
        mf = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        msgs.append(f"manifest 读取失败：{type(e).__name__}: {e}")
    rec = mf.get("docs_sha256") if isinstance(mf, dict) else None
    live = docs_hash()
    if not isinstance(rec, str) or not rec.strip():
        msgs.append("manifest 缺少 docs_sha256 文档指纹（M-16 不允许缺失跳过）")
    if not isinstance(live, str) or not live.strip():
        msgs.append("当前文档指纹无法计算/为空（docs_hash 不可用）")
    if (isinstance(rec, str) and rec.strip() and isinstance(live, str) and live.strip()
            and rec != live):
        msgs.append("文档指纹不一致：改了方案/记录但未重记账")
    cur = code_hash()
    lock = None
    if LOCK.exists():
        try:
            lock = json.loads(LOCK.read_text(encoding="utf-8"))
            if c["VERSION"] is not None and int(lock.get("version", -1)) != c["VERSION"]:
                msgs.append(f"version_lock 版本 {lock.get('version')} ≠ VERSION {c['VERSION']}")
            lock_docs = lock.get("docs_sha256")
            if not isinstance(lock_docs, str) or not lock_docs.strip():
                msgs.append("version_lock 缺少 docs_sha256")
            elif isinstance(live, str) and live.strip() and lock_docs != live:
                msgs.append("version_lock 的 docs_sha256 与当前文档指纹不一致")
            if lock.get("code_sha256") != cur:
                msgs.append("代码/文档树与 version_lock 不一致（回退不完整或发布未写锁）")
        except Exception as e:  # noqa: BLE001
            msgs.append(f"version_lock 读取失败：{type(e).__name__}: {e}")
    else:
        msgs.append("缺少 version_lock.json（--write 生成）")
    return (not msgs), msgs, {"carriers": c, "lock": lock, "code_sha256": cur}


def write_lock() -> None:
    c = carriers()
    missing = [k for k, v in c.items() if v is None]
    if missing:
        raise SystemExit(f"版本载体缺失或无法解析，拒绝写锁：{missing}（{c}）")
    if len(set(c.values())) != 1:
        raise SystemExit(f"版本载体不一致，拒绝写锁：{c}")
    dh = docs_hash()
    if not isinstance(dh, str) or not dh.strip():
        raise SystemExit("当前文档指纹无法计算/为空，拒绝写锁")
    try:
        mf = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"manifest 读取失败，拒绝写锁：{type(e).__name__}: {e}")
    rec = mf.get("docs_sha256") if isinstance(mf, dict) else None
    if not isinstance(rec, str) or not rec.strip():
        raise SystemExit("manifest 缺少 docs_sha256，拒绝写锁")
    if rec != dh:
        raise SystemExit("manifest.docs_sha256 与当前文档指纹不一致，拒绝写锁（先重记指纹）")
    LOCK.write_text(json.dumps({
        "version": c["VERSION"],
        "docs_sha256": dh,
        "code_sha256": code_hash(),
        "note": "回退时必须整体恢复 VERSION/manifest/文档/代码/lock，--check 才通过",
    }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"version_lock.json v{c['VERSION']} 已写入")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    if args.write:
        write_lock()
        return 0
    ok, msgs, info = check()
    print(("✓ 版本/文档/代码锁一致" if ok else "✗ 版本一致性失败"))
    for m in msgs:
        print("  ✗ " + m)
    return 0 if ok else 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
