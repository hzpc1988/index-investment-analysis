#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""remote_sync.py —— 不依赖 git 的「取最新程序 / 发布修复」通道（v78 新增）。

## 为什么需要它

用户的要求是：**跨终端（电脑/手机/平板）、跨平台（WorkBuddy/千问/DeepSeek Harness）、
跨对话，全自动上传下载最新程序版本。** 旧实现把这件事全押在 `git` 上：

    bootstrap.py / install_autosync.py / gsync.py / zhisu --sync / release.py
    全部 subprocess 调 git；pre-commit 闸门也依赖 git。

现实是：中文 Windows 默认没有 git，DSH 桌面端没有 git，很多沙箱也没有。
于是「换台机器拿最新版」这件事**在用户最常用的环境里根本跑不起来**。
（这也是本轮复查里框架/平台专家共同确认的 P0。）

## 它怎么做

只用 Python 标准库 + Gitee 开放 API：

  · 读：公开仓库 `GET /git/trees/{sha}?recursive=1` → 每文件 git blob sha
        → 与本地按同样算法算出的 sha 比较 → 只下载真正变了的文件（原子写）。
        不需要凭据、不需要 clone，手机/平板上任何能跑 Python 的环境都能用。
  · 写：带 Gitee 写 token 时，用 contents API 逐文件提交到指定分支。
        没有 git 也能发布（本项目 v78 的修复分支就是这么推上去的）。

## 用法

    python3 remote_sync.py status                 # 本地 vs 远端：差多少、差哪些
    python3 remote_sync.py pull                   # 拉最新（保留本地改动，不覆盖）
    python3 remote_sync.py pull --force           # 强制覆盖（危险）
    python3 remote_sync.py install --dest DIR     # 全新终端：整份下载到 DIR
    python3 remote_sync.py push -m "说明" --branch main
                                                  # 需要写 token；默认推送到当前分支

## 凭据

写操作需要 Gitee 私人令牌，三种来源（优先级从高到低）：
  1. 环境变量 `GITEE_TOKEN`（可再给 `GITEE_USER`，默认 rising-of-the-dragon）
  2. `~/.gitee_credential`（一行 `https://user:TOKEN@gitee.com`，与 git_credential.py 同格式）
  3. 仓库根目录 `.gitee_credential`（**已在 .gitignore 里，绝不进库**）
读操作（status/pull/install）不需要任何凭据。

## 边界（诚实）

  · 手机/平板：需要能运行 Python 3.9+；纯网页/聊天窗口没有文件系统，本脚本无法覆盖，
    那类平台只能通过「让对话里的 AI 调用远端 API 出报告」的方式用（见 README）。
  · 上传只支持「文本文件逐文件提交」，不支持历史改写；需要改历史时要真 git。
  · 自动拉取：本脚本可被 `preflight.py` / `zhisu --sync` / 任意 AI 开场命令调用；
    真正的「无人值守后台」需要装到调度器（cron/计划任务），本脚本只负责可执行的那一步。
"""
from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent
REPO = os.environ.get("IIA_REPO", "rising-of-the-dragon/index-investment-analysis")
API = f"https://gitee.com/api/v5/repos/{REPO}"
RAW = f"https://gitee.com/{REPO}/raw"
STATE_FILE = BASE / ".iia_sync.json"
DEFAULT_USER = os.environ.get("GITEE_USER", "rising-of-the-dragon")

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "pytest-cache-files", "reports",
             "cache", "publish_cache", ".mypy_cache", "node_modules",
             ".test_tmp", "_test_tmp", ".pytest_tmp", ".workflow", "_idx", "_screen_20261030",
             "_sync_conflicts", "_secrets", ".secrets", ".ssh", ".aws", ".gnupg"}

#: R-02：即使 `.gitignore` 被误删/不完整，也绝不能进入上传集合的凭据路径。
_SECRET_DIR_NAMES = {".secrets", "_secrets", ".ssh", ".aws", ".gnupg"}
_SECRET_FILE_PATTERNS = (
    ".env", ".env.*", ".env-*", ".env*", ".envrc", ".envrc.*", "*.env",
    ".gitee_credential", "gitee_credential.txt",
    "*_credential.txt", "*_credentials.txt", "*credential*.txt",
    "*.token", "*_token.txt", "token.txt", "tokens.txt", "lixinger_token.txt",
    "*.key", "*.pem", "*.p12", "*.pfx", "*.secret",
    ".netrc", "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*.ppk",
    "credentials.json", "secrets.json", "token.json", "auth.json",
)

_ORIGINAL_STATE_FILE = STATE_FILE


# ---------------------------------------------------------------- 基础
def git_blob_sha(data: bytes) -> str:
    """git 的 blob 对象哈希：sha1("blob {len}\\0" + data)。用来和远端 tree 直接比。"""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


#: 与 `.gitattributes` 的 `* text=auto eol=lf` 一致：文本统一按 LF 比较/上传。
#: 二进制按原字节处理；这些冻结证据包显式 `-text`，即使含 CRLF 也不能改写。
_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".parquet", ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".mp3",
    ".xls", ".xlsx", ".doc", ".docx", ".ppt", ".pptx",
})
_NO_EOL_NORMALIZE_PREFIXES = ("official_evidence/calendar_history/",)


def sync_bytes(rel: str, data: bytes) -> bytes:
    """工作区字节 → 与 Git 行尾规则一致的同步字节。

    Windows 检出可能把已跟踪文本写成 CRLF，但 Git 以 LF 计算 blob。直接对
    原始工作区字节哈希会把这种文件误判成改动，并触发无意义的上传/全量 CI。
    """
    rel_posix = str(rel).replace("\\", "/").lstrip("./")
    if rel_posix.startswith(_NO_EOL_NORMALIZE_PREFIXES):
        return data
    if pathlib.PurePosixPath(rel_posix).suffix.lower() in _BINARY_SUFFIXES:
        return data
    if b"\x00" in data[:8000]:
        return data
    return data.replace(b"\r\n", b"\n")


def _skip(path: pathlib.Path) -> bool:
    return _skip_under(path, BASE)


def _skip_under(path: pathlib.Path, root: pathlib.Path) -> bool:
    root = pathlib.Path(root)
    try:
        rel = path.relative_to(root)
    except ValueError:
        try:
            rel = path.resolve().relative_to(root.resolve())
        except (OSError, ValueError):
            return True
    if _is_secret_rel(rel.as_posix()):
        return True
    if any(part in SKIP_DIRS for part in rel.parts):
        return True
    if any(part.startswith(("pytest-of-", "pytest-cache-files-", "reports")) for part in rel.parts):
        return True
    if any(part.startswith(("_v", "analysis_")) and part.endswith(".log") for part in rel.parts):
        return True
    if path.name in (".gitee_credential", ".iia_sync.json", "holdings.json") or path.suffix in (".pyc", ".tmp", ".log"):
        return True
    return False


def _is_secret_rel(rel: str) -> bool:
    """判断相对路径是否命中凭据目录/文件名规则（与 `.gitignore` 的防线独立）。"""
    parts = [p for p in str(rel).replace("\\", "/").split("/") if p]
    if not parts:
        return False
    if any(p.lower() in _SECRET_DIR_NAMES for p in parts[:-1]):
        return True
    if any(p.lower().startswith(".env") for p in parts):
        return True
    name = parts[-1].lower()
    # H-01：.env / .env.* / .env-* / .envrc / .envrc.* / .env_* 等全部环境文件
    # 一律按凭据路径硬拒绝，不只认 `.env` 与 `.env.` 前缀。
    if name.startswith(".env"):
        return True
    return any(fnmatch.fnmatchcase(name, pat) for pat in _SECRET_FILE_PATTERNS)


def _is_linkish(p: pathlib.Path) -> bool:
    """符号链接或 Windows junction（`is_symlink()` 不认 junction）。"""
    try:
        if p.is_symlink():
            return True
    except OSError:
        pass
    isj = getattr(os.path, "isjunction", None)
    if isj is not None:
        try:
            if isj(p):
                return True
        except OSError:
            pass
    # Python 3.11 的 os.path 没有 isjunction；Windows 上仍必须靠 lstat 的
    # FILE_ATTRIBUTE_REPARSE_POINT 识别 junction（3.11 CI 曾因此漏检目标内 junction）。
    try:
        st = os.lstat(p)
        attrs = getattr(st, "st_file_attributes", 0)
        reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if attrs & reparse:
            return True
    except OSError:
        pass
    return False


def _has_link_component(root: pathlib.Path, rel: str) -> bool:
    cur = pathlib.Path(root)
    for part in pathlib.PurePosixPath(rel).parts:
        cur = cur / part
        if _is_linkish(cur):
            return True
    return False


def _read_gitignore(root: pathlib.Path) -> list[tuple[str, bool, bool, bool]]:
    """无 git 回落的极简 `.gitignore` 解析：[(pattern, negated, dir_only, anchored)]。"""
    p = pathlib.Path(root) / ".gitignore"
    out: list[tuple[str, bool, bool, bool]] = []
    if not p.is_file():
        return out
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        neg = line.startswith("!")
        if neg:
            line = line[1:].strip()
        if not line:
            continue
        dir_only = line.endswith("/")
        if dir_only:
            line = line.rstrip("/")
        anchored = line.startswith("/")
        if anchored:
            line = line[1:]
        if line:
            out.append((line, neg, dir_only, anchored))
    return out


def _gitignored(rel: str, patterns: list[tuple[str, bool, bool, bool]]) -> bool:
    parts = rel.replace("\\", "/").split("/")
    ignored = False
    for pat, neg, dir_only, anchored in patterns:
        matched = False
        for idx in range(1, len(parts) + 1):
            is_dir = idx < len(parts)
            if dir_only and not is_dir:
                continue
            sub = "/".join(parts[:idx])
            if anchored or "/" in pat:
                if fnmatch.fnmatchcase(sub, pat):
                    matched = True
                    break
            elif fnmatch.fnmatchcase(parts[idx - 1], pat):
                matched = True
                break
        if matched:
            ignored = not neg
    return ignored


def _git_listed(root: pathlib.Path) -> list[str] | None:
    """root 是独立 git 仓库顶层时，用 git 自己的 `.gitignore` 语义列候选文件。

    只在 `show-toplevel == root` 时启用：测试/临时目录常位于主仓库的忽略目录内，
    直接把 git 结果当候选会被父仓库的忽略规则误伤成空集。
    """
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        if top.returncode != 0:
            return None
        if pathlib.Path(top.stdout.strip()).resolve() != pathlib.Path(root).resolve():
            return None
        r = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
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


def local_files(root: pathlib.Path) -> dict[str, str]:
    """受管本地文件集合。

    R-02：有独立 git 仓库时直接用 `git ls-files --cached --others --exclude-standard`
    （完整遵守 `.gitignore`）；无 git 时用同规则的最小 `.gitignore` 解析 + 凭据
    硬拒绝清单回落。无论哪条路，凭据目录/文件名永不进入集合。
    """
    root = pathlib.Path(root).resolve()
    out: dict[str, str] = {}
    listed = _git_listed(root)
    patterns = _read_gitignore(root) if listed is None else []
    candidates = listed if listed is not None else []
    if listed is None:
        for p in root.rglob("*"):
            try:
                if not p.is_file() or p.is_symlink() or _is_linkish(p):
                    continue
            except OSError:
                continue
            rel = p.relative_to(root).as_posix()
            if _skip_under(p, root) or _gitignored(rel, patterns):
                continue
            candidates.append(rel)
    for rel in sorted(set(candidates)):
        # 统一用 posix 相对路径；拒绝 `..`/绝对/反斜杠等不合规相对路径
        if not _safe_relpath(rel):
            continue
        p = root / rel
        try:
            if not p.is_file() or _has_link_component(root, rel):
                continue
        except OSError:
            continue
        if _skip_under(p, root):
            continue
        try:
            p.resolve().relative_to(root)
        except (OSError, ValueError):
            continue
        try:
            out[rel] = git_blob_sha(sync_bytes(rel, p.read_bytes()))
        except OSError:
            continue
    return out


class _SameOriginHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """N-01：自包含同源 HTTPS 策略（不依赖 token_restore/其它仓库模块）。

    setup.ps1 全新安装只会复制 remote_sync.py 单文件到临时目录执行，因此安全
    opener 必须只用标准库。跨源/换端口/HTTPS→HTTP 在发请求前拒绝并关闭响应。
    """

    @staticmethod
    def _origin(parts) -> tuple[str, str, int | None]:
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = None
        if port is None:
            port = 443 if scheme == "https" else (80 if scheme == "http" else None)
        return scheme, host, port

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        def reject(reason: str):
            try:
                if fp is not None:
                    fp.close()
            except Exception:                              # noqa: BLE001
                pass
            raise urllib.error.HTTPError(req.full_url, code, reason, headers, fp)

        try:
            target = urllib.parse.urljoin(req.full_url, newurl)
            old = urllib.parse.urlsplit(req.full_url)
            new = urllib.parse.urlsplit(target)
        except ValueError:
            reject("拒绝无法解析的重定向地址")
        if old.scheme.lower() != "https" or new.scheme.lower() != "https":
            reject("拒绝重定向到非 https 地址")
        same_origin = self._origin(old) == self._origin(new)
        # Gitee 自 2026-12 起把 /raw/ 文件 302 到其签名 CDN；只允许这一条固定
        # 目标域的跨源跳转（HTTPS、无凭据、端口 443），其它跨源仍拒绝。
        gitee_cdn = (
            old.hostname in ("gitee.com", "www.gitee.com")
            and new.hostname == "raw.giteeusercontent.com"
            and new.scheme.lower() == "https"
            and not new.username and not new.password
            and self._origin(new)[2] == 443
        )
        if (not same_origin and not gitee_cdn) or new.username or new.password:
            reject("拒绝跨源重定向（仅允许同源 https）")
        return super().redirect_request(req, fp, code, msg, headers, target)


def _build_safe_opener():
    """H-05/N-01：标准库自包含 opener：同源 HTTPS 重定向 + 证书校验。"""
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _SameOriginHTTPSRedirectHandler(),
    )


def _open_safe(req: urllib.request.Request, timeout: float):
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if not url.lower().startswith("https://"):
        raise RuntimeError("remote_sync 仅允许 https:// 初始地址（拒绝明文/降级请求）")
    return _build_safe_opener().open(req, timeout=timeout)


class _ClosedHTTPError(urllib.error.HTTPError):
    """R-01：底层响应已关闭，但把错误体缓存在内存中，保持 e.read() 可读。"""

    def __init__(self, original: urllib.error.HTTPError, body: bytes, fp):
        super().__init__(
            getattr(original, "filename", getattr(original, "url", "")),
            original.code, original.msg, getattr(original, "hdrs", original.headers), fp)
        self._cached_body = body
        self._cached_pos = 0

    def read(self, amt=None):
        if amt is None or amt < 0:
            data = self._cached_body[self._cached_pos:]
            self._cached_pos = len(self._cached_body)
            return data
        data = self._cached_body[self._cached_pos:self._cached_pos + int(amt)]
        self._cached_pos += len(data)
        return data

    def readline(self, limit=-1):
        if self._cached_pos >= len(self._cached_body):
            return b""
        end = self._cached_body.find(b"\n", self._cached_pos)
        end = len(self._cached_body) if end < 0 else end + 1
        return self.read(end - self._cached_pos)

    def readlines(self, hint=-1):
        lines = []
        while self._cached_pos < len(self._cached_body):
            line = self.readline()
            if not line:
                break
            lines.append(line)
        return lines

    def __iter__(self):
        return iter(self.readlines())


def _close_http_error_keep_body(e: urllib.error.HTTPError) -> urllib.error.HTTPError:
    """R-01：读取错误体→关闭响应（避免 SSLSocket ResourceWarning）→返回可读缓存异常。"""
    if isinstance(e, _ClosedHTTPError):
        return e
    fp = getattr(e, "fp", None)
    try:
        raw = e.read()
        body = raw if isinstance(raw, (bytes, bytearray)) else bytes(raw or b"")
    except Exception:                                     # noqa: BLE001
        body = b""
    try:
        e.close()
    except Exception:                                     # noqa: BLE001
        pass
    if fp is None:
        fp = io.BytesIO()
        fp.close()
    return _ClosedHTTPError(e, bytes(body), fp)


def _get(url: str, token: str | None = None, *, raw: bool = False, timeout: float = 30,
         retries: int = 4):
    """GET。对 429/451/5xx 与网络抖动做指数退避重试。

    为什么必须有重试：Gitee 对连续大量 raw 下载会返回 451（实测：105 次提交后
    立刻安装 40 个文件，其中一个中文文件名先 451、1 秒后 200）。自动下载要做到
    「无人值守」，就不能让一次瞬时 451 把安装打断。
    """
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        raise RuntimeError("remote_sync._get 仅允许 https:// 初始地址")
    headers = {"User-Agent": "iia-remote-sync/1.0"}
    if token:
        headers["Authorization"] = "Basic " + base64.b64encode(
            f"{DEFAULT_USER}:{token}".encode()).decode()
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with _open_safe(req, timeout=timeout) as r:
                return r.read() if raw else json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 451, 500, 502, 503, 504) and attempt < retries - 1:
                # R-01：丢弃的错误响应必须先关闭，不能只等 GC。
                try:
                    e.close()
                except Exception:                         # noqa: BLE001
                    pass
                time.sleep(0.8 * (2 ** attempt))
                continue
            raise _close_http_error_keep_body(e)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if attempt < retries - 1:
                time.sleep(0.8 * (2 ** attempt))
                continue
            raise
    raise last if last else RuntimeError("网络请求失败")


def read_token() -> str:
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if tok:
        return tok
    for p in (pathlib.Path.home() / ".gitee_credential", BASE / ".gitee_credential"):
        if p.is_file():
            raw = p.read_text(encoding="utf-8").strip()
            u = urllib.parse.urlsplit(raw if "://" in raw else f"https://{raw}")
            if u.password:
                return u.password
    return ""


# ---------------------------------------------------------------- 路径安全（L-05）

_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}


def _safe_relpath(path: str) -> bool:
    """远端 tree 的 `path` 必须是严格的相对 POSIX 路径。

    拒绝：空值/NUL、绝对路径、盘符、UNC、反斜杠、空段、`.`/`..` 段，
    以及任何一轮 URL 解码后才出现上述形态的编码绕过（`%2e%2e` / `%5c` 等）。
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    variants = [path]
    cur = path
    for _ in range(4):
        nxt = urllib.parse.unquote(cur)
        if nxt == cur:
            break
        variants.append(nxt)
        cur = nxt
    for v in variants:
        if not v or "\x00" in v or "\\" in v or v.startswith("/") or _DRIVE_RE.match(v):
            return False
        if v.startswith("//") or v.endswith("/"):
            return False
        for part in v.split("/"):
            if part in ("", ".", ".."):
                return False
            if ":" in part or any(ord(ch) < 32 for ch in part):
                return False
            # Windows 会吞掉结尾的点和空格，`foo.`/`foo ` 可能撞到已有路径
            if part.endswith((".", " ")):
                return False
            if part.split(".")[0].lower() in _WINDOWS_RESERVED:
                return False
    return True


def _safe_target(dest: pathlib.Path, rel: str) -> pathlib.Path | None:
    """把相对路径拼到目标目录内并验证：不得经符号链接/junction 逃出目标目录。"""
    if not _safe_relpath(rel):
        return None
    dest = pathlib.Path(dest).resolve()
    cur = dest
    for part in pathlib.PurePosixPath(rel).parts:
        cur = cur / part
        if _is_linkish(cur):
            return None
    try:
        resolved = cur.resolve()
        if resolved == dest:
            return None
        resolved.relative_to(dest)
    except (OSError, ValueError, RuntimeError):
        return None
    return cur


def _report_unsafe(path: object) -> None:
    print(f"  ⚠️ 跳过远端非法路径：{path!r}", file=sys.stderr)


class RemoteSnapshot(dict):
    """`{path: {sha,size}}` 快照，并附带被拒绝的非法 tree 路径清单 `unsafe`。

    保留 dict 接口兼容现有调用；`cmd_pull`/`download_to` 读取 `.unsafe` 做
    fail-closed（v393 残余 L-05：只在快照层打印告警会让 pull 仍返回 0）。
    """

    def __init__(self, *args, unsafe: list[str] | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.unsafe: list[str] = list(unsafe or [])


def remote_snapshot(ref: str = "main", *, include_skipped: bool = False,
                    token: str | None = None) -> tuple[str, dict[str, dict]]:
    """返回 (commit_sha, {path: {sha,size}})。

    `include_skipped=True` 用于 push：删除远端旧文件时，必须把 cache/ 等
    被本地忽略的文件也算进来，否则「瘦身」只会删掉一半。
    """
    info = _get(f"{API}/branches/{urllib.parse.quote(ref)}", token)
    sha = info["commit"]["sha"]
    tree = _get(f"{API}/git/trees/{sha}?recursive=1&per_page=1000", token)
    if tree.get("truncated"):
        raise RuntimeError("Gitee tree 被截断，拒绝在残缺清单上同步/删除")
    out = RemoteSnapshot()
    unsafe: list[str] = []
    for t in tree.get("tree", []):
        if t.get("type") != "blob":
            continue
        path = t.get("path")
        if not _safe_relpath(path):
            _report_unsafe(path)
            unsafe.append(path if isinstance(path, str) else repr(path))
            continue
        if _is_secret_rel(path):
            # 远端即使被塞进凭据路径，也不拉取、不纳入上传/删除集合。
            continue
        if not include_skipped:
            parts = path.split("/")
            if any(part in SKIP_DIRS for part in parts) or any(
                    part.startswith(("pytest-of-", "pytest-cache-files-", "reports")) for part in parts):
                continue
        out[path] = {"sha": t["sha"], "size": t.get("size", 0)}
    return sha, RemoteSnapshot(out, unsafe=unsafe)


def _deletable(path: str) -> bool:
    """只允许删除受管源码/文档路径；临时、报告、cache、下划线目录永不自动删。"""
    if not path or path.startswith((".", "_")) or not _safe_relpath(path):
        return False
    if _is_secret_rel(path):
        return False
    parts = path.split("/")
    if any(p in SKIP_DIRS or p.startswith(("reports", "pytest-")) for p in parts):
        return False
    return (len(parts) == 1
            or path.startswith(("docs/", "stats/", "iia/", ".github/", "githooks/")))


def _atomic_write(dest: pathlib.Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".iia-", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _state_path() -> pathlib.Path:
    """同步状态文件位置。

    生产环境 `STATE_FILE == BASE/.iia_sync.json`。测试/调用方只替换 `BASE` 时
    自动跟随；若显式替换了 `STATE_FILE` 则尊重显式路径（避免读写仓库根的状态）。
    """
    if STATE_FILE != _ORIGINAL_STATE_FILE:
        return pathlib.Path(STATE_FILE)
    return pathlib.Path(BASE) / ".iia_sync.json"


def _load_state() -> dict:
    try:
        obj = json.loads(_state_path().read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_state_status() -> tuple[dict, str | None]:
    """区分「基线存在且结构有效」与「缺失/损坏」——M-02 不能再把缺失当空基线。"""
    p = _state_path()
    if not p.is_file():
        return {}, f"缺少 {p.name}（同步基线未知）"
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {}, f"{p.name} 无法读取/解析（{type(e).__name__}），同步基线未知"
    if not isinstance(obj, dict) or not isinstance(obj.get("files"), dict):
        return {}, f"{p.name} 结构异常（缺少 files 映射），同步基线未知"
    return obj, None


def _state_baseline(state: dict) -> dict[str, str]:
    """`files` 统一成 {path: 远端 blob sha}。

    兼容旧版 cmd_pull 曾把 `{sha,size}` 字典存进 files 的状态文件。
    """
    raw = state.get("files") if isinstance(state, dict) else {}
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for p, meta in raw.items():
        if isinstance(meta, dict):
            sha = meta.get("sha")
            if isinstance(sha, str):
                out[str(p)] = sha
        elif isinstance(meta, str):
            out[str(p)] = meta
    return out


def _save_state(sha: str, files: dict[str, str], base=None) -> None:
    """写同步状态。`base` 必须是**安装目标目录**：v87 修了一个真实断点。

    `download_to(dest)` 是给别的目录安装用的，旧的 `_save_state` 固定写 `BASE`
    （源码目录），于是全新安装目录里没有 `.iia_sync.json`，而 v85 的入口自更新
    正是靠这个文件判断「这是安装副本」——所以安装后永远不会自动更新。
    """
    target = pathlib.Path(base) if base else pathlib.Path(BASE)
    state_path = (target / ".iia_sync.json") if base is not None else _state_path()
    # 统一只存 {path: sha}；cmd_pull 曾经直接把 remote 的 {sha,size} 存进去，
    # 导致下一次 pull 的 `prev.get(path) != cur` 恒为真（全部误判本地改动）。
    norm: dict[str, str] = {}
    for p, m in (files or {}).items():
        if isinstance(m, dict):
            v = m.get("sha")
            if isinstance(v, str):
                norm[str(p)] = v
        elif isinstance(m, str):
            norm[str(p)] = m
    _atomic_write(state_path, json.dumps(
        {"ref_sha": sha, "files": norm, "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S")},
        ensure_ascii=False, indent=1).encode("utf-8"))


# ---------------------------------------------------------------- 命令实现
def cmd_status(args) -> int:
    tok = read_token() or None
    sha, remote = remote_snapshot(getattr(args, "ref", "main"), token=tok)
    local = local_files(BASE)
    state = _load_state()
    baseline = _state_baseline(state)
    behind = [p for p, meta in remote.items() if local.get(p) != meta["sha"]]
    ahead = [p for p in local if p not in remote]
    dirty = [p for p in local if p in baseline and baseline[p] != local[p]]
    print(f"远端 {getattr(args, 'ref', 'main')} @ {sha[:10]}：{len(remote)} 个文件")
    print(f"本地 {len(local)} 个文件；落后/不同 {len(behind)}；本地新增 {len(ahead)}；"
          f"本地已改（相对上次同步）{len(dirty)}")
    for p in behind[:20]:
        print("  落后:", p)
    for p in ahead[:20]:
        print("  新增:", p)
    for p in dirty[:20]:
        print("  已改:", p)
    print("→ 拉取：python3 remote_sync.py pull" if behind else "✓ 程序文件已是最新")
    return 0


def cmd_pull(args) -> int:
    tok = read_token() or None
    sha, remote = remote_snapshot(args.ref, token=tok)
    local = local_files(BASE)
    state, state_problem = _load_state_status()
    prev = _state_baseline(state)
    baseline_known = state_problem is None
    force = bool(getattr(args, "force", False))
    pulled: list[str] = []
    aligned: list[str] = []       # 本地已与远端一致：合并基线条目也应记为远端 sha
    kept: list[str] = []          # 基线下可证的**真实**本地改动（保留，不覆盖）
    unknown: list[str] = []       # 无基线/基线缺失：无法判断是否本地改动，fail-closed
    failed: list[str] = []        # 下载失败 / SHA 校验失败（绝不混进 kept）
    # 快照层拒绝的非法路径也必须参与失败判定；否则恶意额外路径只告警仍 rc=0。
    invalid: list[str] = list(getattr(remote, "unsafe", []) or [])
    for path, meta in sorted(remote.items()):
        target = _safe_target(BASE, path)
        if target is None or _is_secret_rel(path):
            invalid.append(path)
            _report_unsafe(path)
            continue
        cur = local.get(path)
        if cur == meta["sha"]:
            aligned.append(path)
            continue
        exists = target.is_file()
        # 真实本地改动：状态基线里明确记录过该文件，且本地当前字节仍与基线不同。
        modified_real = baseline_known and exists and path in prev and prev[path] != cur
        if exists and not force:
            if modified_real:
                kept.append(path)
                continue
            # 基线缺失 / 该路径没有基线 / 基线 sha 与本地当前值对不上 → 未知基线。
            # 注意：不能把这种情况当成“本地改动”保留后返回 0（v393 评审 M-02）。
            if not baseline_known or path not in prev or prev.get(path) != cur:
                unknown.append(path)
                continue
        # 新增文件（本地不存在）或基线明确且本地未改 → 下载并校验
        try:
            data = _get(f"{RAW}/{sha}/{urllib.parse.quote(path)}", token=tok, raw=True)
        except Exception as e:               # noqa: BLE001
            print(f"  ✗ {path}：下载失败：{type(e).__name__}: {e}", file=sys.stderr)
            failed.append(path)
            continue
        if git_blob_sha(data) != meta["sha"]:
            print(f"  ✗ {path}：下载内容与远端 sha 不符（校验失败，未写入）", file=sys.stderr)
            failed.append(path)
            continue
        try:
            _atomic_write(target, data)
        except OSError as e:
            print(f"  ✗ {path}：写入失败：{type(e).__name__}: {e}", file=sys.stderr)
            failed.append(path)
            continue
        pulled.append(path)

    state_error: str | None = None
    # M-02 残余：部分失败也要保存**合并后的基线**：
    #   · 已成功写入 / 已与远端一致的文件 → 记录远端 sha；
    #   · 下载/校验失败、未知基线、真实本地改动 → 保留旧基线（绝不直接保存整个 remote 洗白）；
    #   · 存在非法远端路径时整次不更新状态并保持非零（L-05 残余 fail-closed）。
    merged = {p: h for p, h in prev.items() if p in remote}
    for p in aligned + pulled:
        if p in remote:
            merged[p] = remote[p]["sha"]
    if not invalid and merged != prev:
        try:
            _save_state(sha, merged)
        except OSError as e:
            state_error = f"{type(e).__name__}: {e}"
            print(f"  ✗ 同步状态写入失败：{state_error}", file=sys.stderr)

    problems = bool(unknown or failed or invalid or state_error)
    summary = f"已更新 {len(pulled)} 个文件"
    if kept:
        summary += f"，保留 {len(kept)} 个本地改动（--force 可覆盖）"
    print(("✗ " if problems else "✓ ") + summary)
    if state_problem and (unknown or failed or invalid):
        print(f"  ⋯ 同步基线：{state_problem}", file=sys.stderr)
    if kept:
        for p in kept[:20]:
            print(f"  ⋯ 保留本地改动（基线可证）：{p}", file=sys.stderr)
        print("  → 确认可覆盖本地改动后运行：python remote_sync.py pull --force",
              file=sys.stderr)
    if unknown:
        print(f"⚠️ 未知基线 {len(unknown)} 个：无法确认本地文件是否为旧版本，未覆盖、未计为成功",
              file=sys.stderr)
        for p in unknown[:20]:
            print(f"   ? {p}", file=sys.stderr)
        print("  → 下一步：先备份本地文件；确认无需保留后运行 "
              "`python remote_sync.py pull --force` 覆盖，或运行 "
              "`python remote_sync.py install --dest <新目录>` 安装到干净目录。",
              file=sys.stderr)
    if failed:
        print(f"✗ 校验/下载失败 {len(failed)} 个：未写入、未计入成功", file=sys.stderr)
        for p in failed[:20]:
            print(f"   ✗ {p}", file=sys.stderr)
        print("  → 下一步：检查网络/代理后重试；若持续校验失败，不要信任该下载内容，"
              "改用 git 核对远端来源。", file=sys.stderr)
    if invalid:
        print(f"✗ 非法远端路径 {len(invalid)} 个：已跳过并拒绝写入", file=sys.stderr)
        print("  → 下一步：远端 tree 可能被投毒或配置了不可信仓库，请核对 "
              "IIA_REPO / 远端分支后再同步。", file=sys.stderr)
    return 1 if problems else 0


def download_to(dest, ref: str = "main", token: str | None = None) -> tuple[int, int, str]:
    """把 `ref` 的最新程序下载/更新到 `dest`（无 git 安装与更新的共用实现）。

    返回 `(更新文件数, 远端文件总数, 远端 commit sha)`。与远端 blob sha 相同的
    文件会被跳过；本地改动会被覆盖——这是「安装/对齐」语义，若要保留本地改动请用
    `pull`（它有本地改动保护）。
    """
    raw_dest = pathlib.Path(dest).expanduser()
    if _is_linkish(raw_dest):
        print("✗ 目标目录本身是符号链接/junction，拒绝安装/更新（未写入、未更新同步状态）",
              file=sys.stderr)
        raise RuntimeError("目标目录本身是链接/重解析点，已拒绝安装/更新")
    sha, remote = remote_snapshot(ref, token=token)
    snapshot_unsafe = list(getattr(remote, "unsafe", []) or [])
    if snapshot_unsafe:
        # L-05 残余：恶意 tree 不能只告警后返回成功/写状态；安装语义整次拒绝。
        print(f"✗ 远端 tree 含 {len(snapshot_unsafe)} 个非法路径，拒绝写入并拒绝更新同步状态：",
              file=sys.stderr)
        for p in snapshot_unsafe[:20]:
            print(f"   ? {p!r}", file=sys.stderr)
        raise RuntimeError("远端 tree 含非法/不安全路径，已拒绝安装/更新")
    dest = raw_dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    skipped_remote: list[str] = []
    unsafe_targets: list[str] = []
    targets: dict[str, pathlib.Path] = {}
    # 先对全部路径做目标侧预检：任一目标位于链接/junction 内就整次失败，
    # 不写任何文件、不更新 .iia_sync.json、cmd_install 非零退出。
    for path, _meta in sorted(remote.items()):
        if not _safe_relpath(path) or _is_secret_rel(path):
            skipped_remote.append(path)
            _report_unsafe(path)
            continue
        target = _safe_target(dest, path)
        if target is None:
            unsafe_targets.append(path)
            continue
        targets[path] = target
    if unsafe_targets:
        print(f"✗ 目标目录含 {len(unsafe_targets)} 个非法/不安全路径（链接/junction/重解析点），"
              "整次拒绝安装/更新：未写入任何文件、未更新 .iia_sync.json",
              file=sys.stderr)
        for p in unsafe_targets[:20]:
            print(f"   ? {p!r}", file=sys.stderr)
        raise RuntimeError("目标目录含链接/重解析点（或解析后越界），已拒绝安装/更新")
    for path, meta in sorted(remote.items()):
        if path not in targets:
            continue
        target = targets[path]
        if target.is_file() and git_blob_sha(target.read_bytes()) == meta["sha"]:
            continue
        data = _get(f"{RAW}/{sha}/{urllib.parse.quote(path)}", token=token, raw=True)
        if git_blob_sha(data) != meta["sha"]:
            raise RuntimeError(f"{path}：下载内容与远端 sha 不符")
        _atomic_write(target, data)
        n += 1
        if n % 10 == 0:
            time.sleep(0.2)
    if skipped_remote:
        print(f"  ⚠️ 已跳过 {len(skipped_remote)} 个非法/敏感路径，未写入目标目录",
              file=sys.stderr)
    # v85：写同步状态。入口自更新（analyze.py）据此判断「这是 remote_sync 安装的副本」，
    # 只有安装副本才会在用户输入指数名时自动拉最新；开发副本不动。
    _save_state(sha, {p: m["sha"] for p, m in remote.items()
                      if _safe_relpath(p) and not _is_secret_rel(p)}, base=dest)
    return n, len(remote), sha


def cmd_install(args) -> int:
    raw_dest = pathlib.Path(args.dest).expanduser()
    if _is_linkish(raw_dest):
        print("✗ 安装失败：目标目录本身是符号链接/junction，拒绝写入", file=sys.stderr)
        return 1
    dest = raw_dest.resolve()
    tok = read_token() or None
    print(f"往 {dest} 安装 {REPO}（无需 git；带 sha 校验）")
    try:
        # v86：必须走 download_to（它负责写 .iia_sync.json）。
        # 之前这里自己循环下载，状态文件没写，于是「入口自更新」在全新安装上永远不生效。
        n, total, sha = download_to(dest, args.ref, token=tok)
    except Exception as e:  # noqa: BLE001
        print(f"✗ 安装失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"✓ 安装完成：{n}/{total} 个文件，远端 {sha[:10]}")
    print(f"下一步：cd {dest} && python3 preflight.py")
    print("        没有理杏仁 token 时先跑：python3 analyze.py 沪深300 --synthetic")
    return 0


def _contents_get(path: str, ref: str, token: str) -> dict | None:
    q = urllib.parse.urlencode({"ref": ref, "access_token": token})
    try:
        return _get(f"{API}/contents/{urllib.parse.quote(path)}?{q}")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            # R-01：404 是预期分支，不读取 body，但必须显式释放响应。
            try:
                e.close()
            except Exception:                             # noqa: BLE001
                pass
            return None
        raise


def _scan_env_secret_files(root: pathlib.Path | None = None) -> list[str]:
    """H-01：扫描本地所有 .env* 文件的内容（它们已被 local_files 排除上传，但仍不能含凭据）。"""
    base = pathlib.Path(root) if root is not None else pathlib.Path(BASE)
    try:
        import check_no_secret as cns
    except Exception as e:                       # noqa: BLE001
        return [f"环境文件扫描器不可用（{type(e).__name__}: {e}），拒绝上传"]
    problems: list[str] = []
    try:
        for dp, dns, fns in os.walk(base, topdown=True, followlinks=False):
            cur = pathlib.Path(dp)
            dns[:] = [d for d in dns
                      if d not in SKIP_DIRS and d != ".git"
                      and not d.startswith(("reports", "pytest-of-", "pytest-cache-files-"))
                      and not _is_linkish(cur / d)]
            for fn in fns:
                if not fn.lower().startswith(".env"):
                    continue
                p = cur / fn
                if _is_linkish(p):
                    continue
                try:
                    hits = cns.scan_file(p)
                    rel = p.relative_to(base).as_posix()
                except (OSError, ValueError):
                    continue
                for ln, label, _snippet in hits:
                    problems.append(f"{rel}:{ln} [{label}]（环境文件禁止含凭据/禁止上传）")
    except OSError as e:
        problems.append(f"环境文件扫描失败（{type(e).__name__}: {e}），拒绝上传")
    return problems


def scan_upload_secrets(paths) -> list[str]:
    """R-02：对即将上传的文件做路径 + 内容级凭据扫描，返回问题清单。

    路径层再查一次凭据模式（防调用方绕过 `local_files()` 直接传集合）；内容层复用
    `check_no_secret.scan_file()`（安全负责人扩展的规则会自然生效）。扫描器不可用
    时返回问题而不是放行——公开仓库宁可不传，也不能盲传。
    """
    problems: list[str] = []
    base = pathlib.Path(BASE).resolve()
    # 即使 paths 为空，也必须检查本地 .env* 是否含凭据：cmd_push 的 upload_paths
    # 不会包含它们（local_files 已排除），sync_checkpoint 也可能拿到空集合。
    problems.extend(_scan_env_secret_files(base))
    rels = [str(p).replace("\\", "/") for p in paths if str(p)]
    if not rels:
        return list(dict.fromkeys(problems))
    try:
        import check_no_secret as cns
    except Exception as e:                   # noqa: BLE001
        return [f"凭据扫描器不可用（{type(e).__name__}: {e}），拒绝上传"]
    for rel in rels:
        if _is_secret_rel(rel) or not _safe_relpath(rel):
            problems.append(f"{rel}: [敏感/非法路径] 禁止上传")
            continue
        p = base / rel
        if not p.is_file():
            continue
        try:
            hits = cns.scan_file(p)
        except Exception as e:               # noqa: BLE001
            problems.append(f"{rel}: 凭据扫描失败（{type(e).__name__}: {e}）")
            continue
        for ln, label, _snippet in hits:
            # 不回显命中的具体内容，避免把凭据再打印到终端/日志
            problems.append(f"{rel}:{ln} [{label}]")
    return list(dict.fromkeys(problems))


def cmd_push(args) -> int:
    token = read_token()
    if not token:
        print("✗ 没有 Gitee 写 token：设置 GITEE_TOKEN，或写 ~/.gitee_credential。", file=sys.stderr)
        return 2
    # 本地 .env* 若含凭据，必须在任何远端读取/上传（尤其 _post）前失败。
    env_problems = _scan_env_secret_files(BASE)
    if env_problems:
        print("✗ 上传前凭据扫描命中本地环境文件，整次中止（未上传任何文件）：", file=sys.stderr)
        for x in env_problems[:30]:
            print("  - " + x, file=sys.stderr)
        print("  → 移走/脱敏这些环境文件或把敏感值放到仓库外；公开仓库禁止提交凭据。",
              file=sys.stderr)
        return 3
    branch = args.branch or args.ref
    forward = getattr(args, "forward", None)
    # M-10：先完成本地候选/扫描与 dry-run 判断，再做任何远端写（含 forward 建分支）。
    # forward 新分支基于 args.ref；在创建前按 ref 的只读快照计算上传/删除集合。
    sha, remote = remote_snapshot(
        args.ref if forward else (args.branch or args.ref),
        include_skipped=False, token=token)
    local = local_files(BASE)
    changed = sorted(p for p, h in local.items()
                     if p in remote and remote[p]["sha"] != h)
    added = sorted(p for p in local if p not in remote)
    deleted = sorted(p for p in remote if p not in local and _deletable(p))
    upload_paths = changed + added
    problems = scan_upload_secrets(upload_paths)
    if problems:
        print("✗ 上传前凭据扫描命中敏感文件/内容，整次中止（未上传任何文件）：", file=sys.stderr)
        for x in problems[:30]:
            print("  - " + x, file=sys.stderr)
        print("  → 移除/脱敏命中内容或加入 .gitignore；公开仓库禁止提交凭据。",
              file=sys.stderr)
        return 3
    if args.dry_run:
        print(f"将提交 {len(changed)} 改 / {len(added)} 增 / {len(deleted)} 删 到 {branch}")
        for p in (upload_paths + deleted)[:50]:
            print("  ", p)
        return 0
    if forward:
        # push 到新分支：在扫描/干跑通过后才基于 ref 建分支（已存在则继续）
        try:
            _post(f"{API}/branches?access_token={token}",
                  {"branch_name": branch, "refs": args.ref}, token)
            print(f"✓ 已创建分支 {branch}（基于 {args.ref}）")
        except urllib.error.HTTPError as e:
            try:
                body = e.read()[:200].decode("utf-8", "replace")
            finally:
                # R-01：读取错误体后关闭响应（_post 正常路径已包装关闭，这里兜底）。
                e.close()
            if e.code not in (400, 409) or ("already" not in body and "存在" not in body):
                print(f"  分支创建返回 {e.code}：{body!r}（若已存在则继续）")
    ok = 0
    failed: list[str] = []
    def _delete_once(u):
        with _open_safe(urllib.request.Request(u, method="DELETE"), timeout=30) as r:
            return r.read()
    for p in upload_paths:
        data = sync_bytes(p, (BASE / p).read_bytes())
        try:
            payload = {"access_token": token, "content": base64.b64encode(data).decode(),
                       "message": f"{args.message} [{p}]", "branch": branch}
            if p in remote:
                # v78 修：更新时 sha 必须取自**目标分支**。新文件在 main 上还不存在，
                # 取 main 会 404 → 无 sha → PUT 报『sha is missing』（实测）。
                cur = _contents_get(p, branch, token)
                if cur and cur.get("sha"):
                    payload["sha"] = cur["sha"]
                _write_with_retry(lambda u, d: _put(u, d, token),
                                 f"{API}/contents/{urllib.parse.quote(p)}", payload)
            else:
                _write_with_retry(lambda u, d: _post(u, d, token),
                                 f"{API}/contents/{urllib.parse.quote(p)}", payload)
            ok += 1
            print(f"  ✓ {p}")
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", "?")
            print(f"  ✗ {p}：HTTP {code} {str(e)[:160]}", file=sys.stderr)
            failed.append(p)
        time.sleep(0.4)
    for p in deleted:
        try:
            cur = _contents_get(p, branch if forward else args.ref, token)
            if not cur or not cur.get("sha"):
                continue
            q = urllib.parse.urlencode({"access_token": token, "sha": cur["sha"],
                                        "message": f"{args.message} [del {p}]", "branch": branch})
            _write_with_retry(
                _delete_once,
                f"{API}/contents/{urllib.parse.quote(p)}?{q}")
            ok += 1
            print(f"  ✓ 删除 {p}")
        except Exception as e:  # noqa: BLE001
            code = getattr(e, "code", "?")
            print(f"  ✗ 删除 {p}：HTTP {code} {str(e)[:160]}", file=sys.stderr)
            failed.append(p)
        time.sleep(0.4)
    new_sha, _ = remote_snapshot(branch, token=token)
    print(f"✓ 已提交 {ok} 个文件到 {branch}；分支 HEAD = {new_sha[:10]}")
    if failed:
        print(f"✗ {len(failed)} 个文件提交/删除失败，不能视为同步成功", file=sys.stderr)
        return 1
    if not forward:
        print("  提示：直接推 main 前，建议先推一个 review-fix 分支人工核验。")
    return 0



def _write_with_retry(fn, url: str, payload: dict | None = None, *, retries: int = 6):
    """写操作重试：Gitee 对高频 contents 写会返回 403/429（本轮实测）。"""
    last = None
    for attempt in range(retries):
        try:
            return fn(url, payload) if payload is not None else fn(url)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 500, 502, 503, 504) and attempt < retries - 1:
                # R-01：重试前丢弃并关闭错误响应。
                try:
                    e.close()
                except Exception:                         # noqa: BLE001
                    pass
                time.sleep(2.0 * (attempt + 1))
                continue
            raise _close_http_error_keep_body(e)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            if attempt < retries - 1:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise
    raise last if last else RuntimeError("写操作失败")


def _post(url: str, payload: dict, token: str | None = None) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "iia-remote-sync/1.0"}, method="POST")
    try:
        with _open_safe(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise _close_http_error_keep_body(e) from e


def _put(url: str, payload: dict, token: str | None = None) -> bytes:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "iia-remote-sync/1.0"}, method="PUT")
    try:
        with _open_safe(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise _close_http_error_keep_body(e) from e


def cmd_autosync(args) -> int:
    """把「开场自动对齐」装到本机常见调度位置；装不上就打印可照做的命令。"""
    py = sys.executable
    line = f'"{py}" "{BASE / "remote_sync.py"}" pull --quiet'
    if os.name == "nt":
        print("Windows 推荐把下面一行加进 PowerShell $PROFILE：")
        print(f'  Start-Process -WindowStyle Hidden -FilePath "{py}" '
              f'-ArgumentList \'"{BASE / "remote_sync.py"}" pull --quiet\'')
        print("或把本仓库的 sync_now.cmd 放到启动目录。")
        return 0
    print("POSIX 可把下面一行加进 ~/.bashrc / ~/.zshrc 末尾：")
    print(f"  ( {line} >/dev/null 2>&1 & )")
    return 0


def main(argv=None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="不依赖 git 的 Gitee 同步通道（v78）")
    ap.add_argument("--ref", default="main", help="远端分支（默认 main）")
    subp = ap.add_subparsers(dest="cmd", required=True)
    sp = subp.add_parser("status")
    sp.add_argument("--ref", default=argparse.SUPPRESS); sp.set_defaults(func=cmd_status)
    sp = subp.add_parser("pull")
    sp.add_argument("--ref", default=argparse.SUPPRESS); sp.add_argument("--force", action="store_true")
    sp.add_argument("--quiet", action="store_true"); sp.set_defaults(func=cmd_pull)
    sp = subp.add_parser("install")
    sp.add_argument("--ref", default=argparse.SUPPRESS); sp.add_argument("--dest", required=True)
    sp.set_defaults(func=cmd_install)
    sp = subp.add_parser("push")
    sp.add_argument("--ref", default=argparse.SUPPRESS)
    sp.add_argument("-m", "--message", default="chore: sync")
    sp.add_argument("--branch", default=None)
    sp.add_argument("--forward", action="store_true",
                    help="基于 --ref 创建 --branch 再提交（发布分支用）")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_push)
    sp = subp.add_parser("autosync-install"); sp.set_defaults(func=cmd_autosync)
    args = ap.parse_args(argv)
    if getattr(args, "quiet", False):
        try:
            return args.func(args)
        except Exception:  # noqa: BLE001
            return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
