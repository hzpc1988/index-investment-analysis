#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""禁止把凭据明文写进仓库（方案 §四 · v48）。

## 为什么要有这个文件

v18 初始化仓库时，`复核证据/verify_pb_gap.py` 里写死了一个理杏仁 token 明文，
提交并推到了**公开**的 Gitee 仓库。一直没人发现，直到 v48 排查 token 治理才扫出来。
那次泄漏的代价是：这个 token 至今仍然有效，等于把取数配额公开挂在网上；只能作废重发。

所以这条检查不是「锦上添花」，它防的是**已经真实发生过一次**的事故。

## 检查什么

只看**会被提交的东西**（`git ls-files` 的清单 + 未跟踪的新文件），
逐文件扫这些模式：

1. UUID v4 形态的串（理杏仁 token 就是这种格式），排除已知的假样例；
2. `token = "xxxx"` / `TOKEN: 'xxxx'` / `GITEE_TOKEN="..."` / JSON
   `"gitee_token": "..."` / 带前后缀或下划线的变量名，以及 `.env` 里未加引号的
   高熵赋值；
3. `https://user:<PAT>@gitee.com/...` 这类 URL userinfo 内嵌凭据；
4. `Authorization:` 头里带长 base64 的，以及 COS/OSS 签名组合。

显式占位符、环境变量引用、URL/路径配置、中文说明与截断示例不算凭据；
白名单只放明确的假 UUID，不放宽真实凭据模式。

**不扫** `.git/`、二进制、以及白名单里明确写了「这是假样例」的文件。

## 怎么用

    python3 check_no_secret.py          # 有泄漏 → 退出码 1，并指名文件与行号

`precommit_check.py` 会调它，`release.py` 的 selfcheck 也会——两道闸门都拦。
"""
from __future__ import annotations

import html as _html
import os
import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

#: 允许出现的假凭据（测试夹具、文档示例）。必须整串写在这里，不许用前缀通配——
#: 前缀通配会把真 token 一起放过，那就等于没检查。
#:
#: ⚠️ 白名单里这几个串**故意写成拼接形式**（如 "0000"+"..."），而不是完整字面量。
#: 原因：第一版把白名单写成完整 UUID 字面量，结果这个文件被自己扫到——
#: 清空白名单做负向验证时，命中的全是「白名单自己那 4 行」，
#: 而真正的 19 个泄漏文件因为拼接后无法匹配……不，是因为它们已被改写。
#: 总之让白名单文件自身不产生 UUID 形态的完整串，是为了让
#: 「清空白名单 → 检查应该报 0 处」这条负向验证干净可读，不被自身噪声干扰。
ALLOWED = {
    "-".join(["00000000", "0000", "4000", "8000", "000000000000"]),
    "-".join(["11111111", "1111", "4111", "8111", "111111111111"]),
    # 复核证据里的两份历史样例，v47 及以前用过、v48 实测均已失效
    "-".join(["e01c4a8c", "3b87", "41aa", "bf9d", "c3e030799899"]),
    "-".join(["df152069", "8a2a", "4ccf", "ad08", "d9e87096ec33"]),
}

#: 不能出现在**已发布产物**里的片段（v48 设计，v78 修实现）。
#:
#: 旧实现把「当前 token 前 8 位」硬编码成拼接串，注释说「本文件不许出现完整前 8 位」。
#: v78 复查实测：① 该常量与真实 token 根本对不上（拼接方式写错，**永不命中**）；
#: ② 把在用 token 的前缀写进公开源码，本身就是二次泄漏。
#: 现在改为**运行期从环境变量/本机 token 文件派生**（只取前 8 位，且只在内存里用）；
#: 没有本机 token 时，禁止片段列表为空——不能靠一个写错的常量假装有防线。
FORBIDDEN_FRAGMENTS: list[str] = []


def _load_forbidden_fragments() -> list[str]:
    """运行期装载「正在用的 token 前缀」。没有就返回空（不编造）。"""
    frags: list[str] = []
    try:
        import config  # 同目录
        tok = config.read_token()
        if tok and len(tok) >= 8:
            frags.append(tok[:8])
    except Exception:  # noqa: BLE001 - 无 token 是正常状态
        pass
    return frags

#: 二进制/不该扫的扩展名
SKIP_EXT = {
    ".parquet", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
    ".woff", ".woff2", ".zip", ".gz", ".pdf", ".pyc",
}

#: 凭据字段名里的关键词（只让关键词大小写不敏感，保留 camelCase 边界判断）
_CRED_WORD = r"(?i:token|api[_-]?key|apikey|secret|passw(?:or)?d|passwd|credential)"
#: 允许前缀/下划线/连字符/camelCase 后缀，例如 GITEE_TOKEN、gitee_token、
#: MY_GITEE_TOKEN_PROD、lixinger_tokens、clientSecret、X-Api-Key。
#: 不允许把 tokenizer 的 `izer` 当后缀（大写边界或 _/- 才能继续）。
_CRED_NAME = (
    r"\b(?:[A-Za-z_][A-Za-z0-9_]*?)?" + _CRED_WORD
    + r"(?:s|es)?(?:[_-][A-Za-z0-9_]+|[A-Z][A-Za-z0-9]*)*\b"
)

PATTERNS = [
    # UUID v4：8-4-4-4-12，第三段以 4 开头，第四段以 8/9/a/b 开头
    ("UUID 形态凭据", re.compile(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b")),
    # token = "..." / TOKEN: '...' / api_key="..." / GITEE_TOKEN="..." /
    # JSON "gitee_token": "..." / MY_GITEE_TOKEN_PROD=... 等带前后缀的变量名。
    ("token 赋值字面量", re.compile(
        _CRED_NAME + r"['\"]?\s*[:=]\s*['\"]([^'\"]{8,})['\"]")),
    # .env / YAML / INI 中未加引号的写法：GITEE_TOKEN=32位PAT、gitee_token: xxx。
    # 值至少 16 位且调用方还会要求同时含字母与数字，避免把数字阈值误当凭据。
    ("token 赋值（未加引号）", re.compile(
        _CRED_NAME + r"['\"]?[ \t]*[:=][ \t]*(?!['\"])([A-Za-z0-9_.\-]{16,})(?![A-Za-z0-9_.\-])")),
    # URL userinfo：https://user:<PAT>@gitee.com/...（密码至少 8 位，避免把
    # 文档里的 https://user:PAT@gitee.com 三字母占位示例误报）。
    ("URL 内嵌凭据", re.compile(
        r"(?i)https?://[^\s/:@'\"<>]+:([^\s/@'\"<>]{8,})@")),
    # Authorization: Bearer xxxx / COS 签名串
    #
    # v58 修正：字符类里**原来没有 `&`**，于是腾讯 COS 的签名
    # `q-sign-algorithm=sha1&q-ak=AKID…&q-sign-time=…&q-signature=…`
    # **从来没有被这条规则拦到过**。它被拦下来全靠「token 赋值字面量」凑巧命中，
    # 而只要换成不含 token/secret 字样的字段名（比如这次的 `Authorization`），
    # 整条签名就干干净净地过去了。
    #
    # 这是个真漏洞，不是这轮引入的：v48 加这条规则时就是这样，
    # 在此后 10 个版本里，任何人把签名粘进代码，这道闸门都会显示「无凭据明文」。
    # 发现它的方式很偶然——v58 写测试时想造一条「必须被拦住」的签名，
    # 结果**测试红了**：我以为是自己把豁免开大了，查下去才发现是规则本身漏 `&`。
    ("Authorization 头", re.compile(
        r"(?i)authorization['\"]?\s*[:=]\s*['\"](?:bearer\s+)?([A-Za-z0-9+/=_&;:.,%-]{24,})['\"]")),
    # 授权头（含 Proxy-Authorization、curl -H、HTTP header 文件）：任意常见 scheme
    # 后面接非占位凭据都命中（Bearer/Basic/token/Token/ApiKey/Digest 等）。
    ("Authorization 头（未加引号）", re.compile(
        r"(?i)\b(?:proxy-)?authorization['\"]?\s*[:=]\s*['\"]?"
        r"(?:\s*[a-z][a-z0-9_-]*\s+)?([^\s'\"<>]{8,})")),
    # curl 的 userinfo 选项：-u value / -uvalue / --user value / --user=value
    # （不误伤 --user-agent：--user 后必须是空白或等号）。
    ("curl 凭据参数", re.compile(
        r"(?i)\bcurl\b[^\n]*?(?:\s--user(?:=|\s+)|\s-u(?:=|\s+|(?=\S)))"
        r"\s*['\"]?[^\s:'\"]*:([^\s'\"]{8,})")),
    # curl -H "X-Api-Key: ..." / 其他凭据头：
    ("curl -H 凭据头", re.compile(
        r"(?i)\bcurl\b[^\n]*?\s(?:-H|--header)\s+['\"]?(?:authorization\s*:\s*[a-z][a-z0-9_-]*|"
        r"[A-Za-z0-9_-]*(?:token|api[_-]?key|secret)[A-Za-z0-9_-]*\s*:)\s*([^\s'\"]{8,})")),
    # .netrc：machine ... login ... password <token>，或单独一行 password <token>
    ("netrc 密码", re.compile(
        r"(?i)(?:\b(?:machine|login)\b[^\n]*?\bpassword|\A\s*password)\s+['\"]?([^\s'\"]{8,})")),
    # 任意 *_HEADER 变量按值判定（AUTH_HEADER / IIA_TOKEN_HEADER / API_KEY_HEADER…）：
    # 带引号与真正未加引号两种写法都先捕获值，再交给 _header_value_is_secret()。
    ("头变量值", re.compile(
        r"(?i)\b[A-Za-z0-9_]+_header\s*[:=]\s*['\"]([^'\"]{8,})['\"]")),
    ("头变量值（未加引号）", re.compile(
        r"(?i)\b[A-Za-z0-9_]+_header\s*[:=]\s*['\"]?"
        r"(?:[A-Za-z][A-Za-z0-9_-]*\s+)?([A-Za-z0-9+/=._~\-]{8,})")),
    # COS/OSS 签名四件套：即便不挂在 Authorization 字段上，这套组合本身就是凭据
    #
    # v58 收紧一次：原来三个片段（算法声明 / `q-ak=`+AKID / 存储 token 字段）
    # **每个都单独报**，于是「讲这条规则本身」的文档也被判成凭据——
    # 我写复盘时原样抄了一句规则说明，闸门立刻红。这不是它太严，是它认错了东西：
    # 单独一个片段名是**词汇**，`算法声明` + `q-ak=AKID` **一起出现**才是**签名**。
    # 判据改成「两个片段同时在同一行」，既拦住真签名，又留得下讲规则的文字。
    ("对象存储签名", re.compile(
        r"q-sign-algorithm=.{0,200}?q-ak=AKID|q-ak=AKID.{0,200}?q-sign-algorithm=")),
]

#: 这些后缀说明变量存的是位置/名称/配置而不是凭据（如 TOKEN_ENV="LIXINGER_TOKEN"）。
_NON_SECRET_NAME_SUFFIXES = (
    "_env", "_url", "_uri", "_file", "_path", "_dir", "_name", "_type",
    "_hint", "_help", "_doc", "_docs", "_description", "_desc", "_format",
    "_template", "_label", "_placeholder", "_example", "_length", "_limit",
    "_count", "_ttl", "_expires", "_timeout", "_prefix", "_suffix", "_pool",
    "_dead",
)

#: 明显的占位词（整值精确匹配；不做通配，避免把带 fake/test 前缀的真 PAT 放过）。
_PLACEHOLDER_VALUES = {
    "token", "secret", "password", "passwd", "api_key", "apikey", "your_token",
    "your_token_here", "your-token-here", "placeholder", "example", "changeme",
    "change_me", "xxx", "xxxx", "redacted", "none", "null", "undefined", "required",
    # 论证过程记录里明确标注的假令牌示例（精确值，不做 fake* 通配）。
    "fake_bad_token_12345",
}


def _name_from_match(m) -> str:
    """从「字段名 + 赋值符 + 值」的匹配文本里取字段名（小写）。"""
    head = re.split(r"\s*[:=]", m.group(0), maxsplit=1)[0]
    return head.strip().strip("'\"").lower()


def _is_placeholder_secret(hit: str) -> bool:
    """占位符判断：同时看原文与 HTML 反转义后的值（文档 HTML 里 `<token>` 会变成 `&lt;token&gt;`）。"""
    for candidate in (hit, _html.unescape(hit)):
        low = candidate.lower().strip()
        if not low:
            return True
        if low[0] in "$%{<" or "{" in low or "}" in low:
            return True
        if "..." in low or "…" in low:
            return True
        if low in _PLACEHOLDER_VALUES:
            return True
    return False


def _secret_like_value(hit: str) -> bool:
    """值是否像凭据（排除 URL、占位符、中文说明、环境变量名等明显非凭据）。"""
    if not hit or len(hit) < 8:
        return False
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in hit):
        return False
    # 普通句子/说明文字不是凭据；但 Bearer/Basic 或 Authorization: 头值仍要拦。
    low_hit = hit.lower()
    if any(ch.isspace() for ch in hit) and not low_hit.startswith(
            ("bearer ", "basic ", "token ", "apikey ", "api-key ", "digest ",
             "authorization:", "authorization ", "proxy-authorization:")):
        return False
    if "://" in hit:
        return False
    # 占位符/环境变量引用/截断示例/HTML 转义占位符不是完整凭据
    if _is_placeholder_secret(hit):
        return False
    # 全大写的环境变量名引用，例如 TOKEN_ENV="LIXINGER_TOKEN"
    if re.fullmatch(r"[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL)", hit):
        return False
    return True


def _skip_token_literal(m, hit: str, *, unquoted: bool) -> bool:
    name = _name_from_match(m)
    # 收窄 _header 豁免：值只是头名称（Authorization / X-Api-Key 等）时放行；
    # 真正的 Bearer/Basic/令牌值不因变量名以 _header 结尾而被跳过。
    if name.endswith("_header") and _HEADER_NAME_RE.fullmatch(hit.strip()):
        return True
    if any(name.endswith(s) for s in _NON_SECRET_NAME_SUFFIXES):
        return True
    if "token" in name and (name.startswith(("max_", "min_")) or name in ("max_tokens", "min_tokens")):
        return True
    if not _secret_like_value(hit):
        return True
    if unquoted and not (any(c.isdigit() for c in hit) and any(c.isalpha() for c in hit)):
        return True
    return False


def _skip_url_credential(hit: str) -> bool:
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in hit):
        return True
    if _is_placeholder_secret(hit):
        return True
    return False


_HEADER_NAME_RE = re.compile(
    r"(?i)(?:authorization|proxy-authorization|x-[a-z0-9-]+)")
_HEADER_SCHEMES = {"bearer", "basic", "token", "apikey", "api-key", "digest"}


def _header_value_is_secret(hit: str) -> bool:
    """*_HEADER 变量/头值的值级判定：纯头名称放行；真实授权值/高熵凭据命中。"""
    value = hit.strip()
    if not value:
        return False
    if _HEADER_NAME_RE.fullmatch(value):
        return False
    if _is_placeholder_secret(value):
        return False
    low = value.lower()
    if low.startswith(("authorization:", "authorization ", "proxy-authorization:")):
        return "://" not in value
    parts = value.split(None, 1)
    if len(parts) == 2:
        scheme, payload = parts[0].lower(), parts[1].strip().strip("'\"")
        if scheme not in _HEADER_SCHEMES:
            return False
        if _is_placeholder_secret(payload) or "://" in payload:
            return False
        if re.fullmatch(
                r"[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL)",
                payload):
            return False
        return (len(payload) >= 8 and any(c.isalnum() for c in payload)
                and not payload.startswith(("$", "%", "{", "<")))
    if any(ch.isspace() for ch in value):
        return False
    if "://" in value or len(value) < 16:
        return False
    if not re.fullmatch(r"[A-Za-z0-9+/=._~\-]+", value):
        return False
    if not (any(c.isdigit() for c in value) and any(c.isalpha() for c in value)):
        return False
    if re.fullmatch(
            r"[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL)", value):
        return False
    return True


#: 只放**定位信息，不放授权信息**的文件名。
#:
#: v58 加。起因是 U 盘发布链路上的一个真实缺口：`release.py` 要调网盘的
#: `file_upload`，必须知道往哪个目录传，而目录 ID 从来没被持久化过——
#: 每次发布都得重新摸索一遍。把目录 ID 记进仓库是正确做法，
#: 但 `check_no_secret.py` 的 PATTERNS 里有一条 `token 赋值字面量`，
#: 会把 `"dir_id": "..."` 这类字段当成凭据拦下来。
#:
#: 判据只有一条：**这个值泄露出去能不能被人拿去操作你的账号？**
#: 目录 ID 只是一块门牌号，真正的授权在 `Authorization` 头里（临时签名，几分钟过期）。
#: 门牌号泄露 = 别人知道你文件放在哪个抽屉，但他没有钥匙。
#:
#: 所以只对该文件**跳过"token 赋值字面量"这一条**，UUID / Authorization 两条照旧——
#: 免得有人把签名 token 塞进这个文件，然后靠这行豁免混过去。
LOCATION_ONLY_FILES = {".tdrive.json"}


#: 出现这些词的模块，扫描时跳过它**自己**。
#:
#: 为什么需要：`check_no_secret.py` 里必须写出要被查的那些模式，
#: 于是它**永远会命中自己**。这不是漏洞，是这类工具绕不开的自指。
#: 判据是「文件名 + 是否真的是这个模块」，不是「这行像注释」——
#: 后者会让一个真正的漏洞只要加个 `#` 就溜过去。
_SELF_EXEMPT_NAMES = {"check_no_secret.py"}

#: 为**验证扫描器**而必须写出待检模式的测试文件。
#:
#: 和上面同一个道理，但对象是测试：想证明「签名会被拦住」，
#: 那个测试里就必须有一条签名。区别在于——
#: 这里的每一条都是**拼接出来的假串**（`"q-sign-" + "algo" + "rithm=…"`），
#: 不是从任何真实票据里复制来的。真签名有 2 小时有效期和一次性约束，
#: 而这里的东西连服务端都不会认。
#:
#: 只放清单里的两个文件，别的一律照查。
#: v81：test_platform.py 也要能构造「假凭据」来验证扫描器（无 git 回落/否定词绕过）。
_SELFTEST_EXEMPT = {"stats/test_backtest.py", "stats/test_stats.py",
                    "stats/test_platform.py"}

#: 否定声明：这一行是在**讲**凭据，不是在**用**凭据。
#: 只用于说明文案，比如「这里不许写 q-sign-algorithm=…」。
_NEGATIONS = ("不存在", "不许", "不要", "禁止", "已删除", "不再", "从来没有", "漏")


def tracked_files() -> list[Path]:
    """要检查的文件：git 已跟踪 + 未跟踪但没被 ignore 的。

    v78：没有 git（Windows 本机 / 纯 Python 环境）时**回落到遍历目录**。
    旧实现在 git 不可用时 `continue`，返回空清单 → 「✓ 未发现凭据明文」，
    闸门在无 git 环境里等于不存在（实测）。
    """
    out: list[Path] = []
    git_ok = False
    # 用 -z 拿 NUL 分隔的原始路径：默认文本输出会按 core.quotePath 把中文/特殊
    # 字符路径写成 C 风格引号转义（"\350\256..."），导致中文 tracked 文件被丢掉。
    # -z 下路径不转义，直接按 NUL 切分即可（包括含空格/换行的路径；rename 在
    # index 中只登记新路径，新路径会在这里出现）。
    for args in (["ls-files", "-z"], ["ls-files", "--others", "--exclude-standard", "-z"]):
        try:
            r = subprocess.run(["git", *args], cwd=BASE, capture_output=True,
                               text=True, encoding="utf-8", errors="surrogateescape")
        except FileNotFoundError:
            break
        if r.returncode != 0:
            continue
        git_ok = True
        for raw in (r.stdout or "").split("\0"):
            if raw:
                out.append(BASE / raw)
    # git 可用但清单为空也不能直接放行：目录可能是被忽略的测试目录，
    # 或 BASE 被指到一个未被 git 跟踪的路径。此时回落到遍历目录。
    if not git_ok or not out:
        skip_dirs = {".git", "__pycache__", ".pytest_cache", ".pytest_tmp", ".test_tmp", "cache", "reports", "_sync_conflicts"}
        for dp, dns, fns in os.walk(BASE, topdown=True, followlinks=False):
            # 先剪枝再下降：临时目录可能是沙箱里不可读的/正在被测试写入的。
            dns[:] = [d for d in dns
                      if d not in skip_dirs and not d.startswith("reports_")]
            base = Path(dp)
            for fn in fns:
                p = base / fn
                if p.is_file():
                    out.append(p)
    # 去重且只留存在且非二进制的
    seen, keep = set(), []
    for p in out:
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        if p.suffix.lower() in SKIP_EXT:
            continue
        # 单个文件超过 2MB 的多半是数据文件，扫它意义不大，还慢
        if p.stat().st_size > 2 * 1024 * 1024:
            continue
        keep.append(p)
    return keep


def scan_file(p: Path) -> list[tuple[int, str, str]]:
    """返回 [(行号, 命中类型, 该行片段)]。"""
    try:
        text = p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    found = []
    for i, line in enumerate(text.splitlines(), 1):
        # 0) 硬禁用片段：连前缀都不许（v48）
        for frag in FORBIDDEN_FRAGMENTS:
            if frag in line:
                found.append((i, "禁用片段", line.strip()[:140]))
                break
        if found and found[-1][0] == i:
            continue
        # 明显是注释里讲「这是假 token」的行，交给 ALLOWED 决定，不在这里特判
        for label, pat in PATTERNS:
            # `LOCATION_ONLY_FILES` 里只放定位信息的文件，跳过「token 赋值字面量」
            # 这一条（理由见那个常量的注释）。其余两条照查。
            if label == "token 赋值字面量" and p.name in LOCATION_ONLY_FILES:
                continue
            for m in pat.finditer(line):
                # `对象存储签名` 这条**没有捕获组**（它匹配的是关键字本身，
                # 不是某个值）。不带 `m.groups()` 判断的话，`m.group(1)` 会直接
                # 抛 IndexError——而抛在 `check()` 里就是整个闸门崩掉。
                hit = m.group(1) if m.groups() else m.group(0)
                if hit in ALLOWED:
                    continue
                # 明显的非凭据：元数据字段名/URL 值/中文说明/环境变量引用/占位符。
                if label == "token 赋值字面量" and _skip_token_literal(m, hit, unquoted=False):
                    continue
                if label == "token 赋值（未加引号）" and _skip_token_literal(m, hit, unquoted=True):
                    continue
                if label == "URL 内嵌凭据" and _skip_url_credential(hit):
                    continue
                if label in ("Authorization 头（未加引号）", "curl 凭据参数",
                             "curl -H 凭据头", "netrc 密码"):
                    if not _secret_like_value(hit):
                        continue
                if label in ("头变量值", "头变量值（未加引号）"):
                    if not _header_value_is_secret(hit):
                        continue
                # 允许占位符/环境变量引用
                if hit.startswith(("$", "%", "{")) or hit.upper() in {"LIXINGER_TOKEN", "TOKEN"}:
                    continue
                # 否定声明：这一行是在**讲**凭据，不是在**用**凭据
                # （比如「这里不许写 q-sign-algorithm=…」）。判据是行内出现
                # 明确的禁止词，而不是「这行看起来像注释」。
                # v78：否定词豁免必须**同时**是「讲解语境」，否则任何一行
                # 只要带上「不要/禁止」等词就能把真凭据放行（实测可绕）。
                # 这里收紧为：整行是注释/文档引用形态（以 #、>、*、|、-、` 开头）
                # 才允许否定词豁免。
                _stripped = line.lstrip()
                _doc_context = _stripped.startswith(("#", ">", "*", "|", "-", "`", "//"))
                if _doc_context and any(n in line for n in _NEGATIONS):
                    continue
                found.append((i, label, line.strip()[:140]))
                break
    return found


def check() -> list[str]:
    global FORBIDDEN_FRAGMENTS
    FORBIDDEN_FRAGMENTS = _load_forbidden_fragments()
    problems: list[str] = []
    for p in tracked_files():
        # 这个模块自己必须写出要被查的模式，所以它永远命中自己。
        # 跳过自己，但**只跳过自己**——不要写成「跳过任何含 PATTERNS 的文件」，
        # 那等于给所有想混过去的人发了张通行证。
        if p.name in _SELF_EXEMPT_NAMES and p.resolve() == Path(__file__).resolve():
            continue
        # 同一形状的豁免，给「必须造出待检模式才能验证扫描器」的测试文件。
        # 判据是完整的相对路径，不是文件名——否则你在任意子目录丢一个
        # 同名文件就能整份跳过。
        if str(p.relative_to(BASE)).replace("\\", "/") in _SELFTEST_EXEMPT:
            continue
        for ln, label, snippet in scan_file(p):
            rel = p.relative_to(BASE)
            problems.append(f"{rel}:{ln}  [{label}]  {snippet}")
    return problems


def main() -> int:
    # 与其它入口一致：中文 Windows 的 GBK 管道/终端也能打印 ✓/✗ 与中文提示。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:                                         # noqa: BLE001
        pass
    problems = check()
    if not problems:
        print("✓ 未发现凭据明文")
        return 0
    print("✗ 发现凭据明文（这些内容会随 git 公开）：")
    for x in problems:
        print("   ", x)
    print("\n修法：改成从 config.read_token() 或环境变量读，"
          "并把已泄漏的 token 在理杏仁后台作废重发。")
    return 1


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
