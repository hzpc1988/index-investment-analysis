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

`selfcheck.py`（含静态门禁模式）、`ci_check.py`、`release.py` 都会调用它拦凭据明文。
"""
from __future__ import annotations

import html as _html
import codecs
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
        # 安全扫描只读现存凭据，绝不能触发“分析入口”专用的一次自动恢复。
        tok = config.read_token(allow_restore=False)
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
    # 无冒号 userinfo：https://<PAT>@gitee.com/...（由 validator 要求高熵/含数字）
    ("URL 无冒号凭据", re.compile(
        r"(?i)https?://([^\s/:@'\"<>]{8,})@")),
    # Authorization: Bearer xxxx / COS 签名串
    #
    # v58 修正：字符类里**原来没有 `&`**，于是腾讯 COS 的签名
    # `q-sign-algorithm` 与 `q-ak=AKID` 同时出现（完整示例拆开描述，避免扫描器自噪声）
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
        r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9_]+_)?(?:proxy-)?authorization"
        r"['\"]?\s*[:=]\s*['\"]?"
        r"(?:\s*[a-z][a-z0-9_-]*\s+)?([^\s'\"<>]{8,})")),
    # curl 的 userinfo 选项：-u value / -uvalue / --user value / --user=value
    # （不误伤 --user-agent：--user 后必须是空白或等号）。
    ("curl 凭据参数", re.compile(
        r"(?i)\bcurl\b[^\n]*?(?:\s--(?:proxy-)?user(?:=|\s+)|\s-[uU](?:=|\s+|(?=\S)))"
        r"\s*['\"]?[^\s:'\"]*:([^\s'\"]{8,})")),
    # curl -H "X-Api-Key: ..." / 其他凭据头：
    # curl -H/--header 任意自定义认证头：完整解析 key:value 后复用
    # _header_value_is_secret() 做值级判定（不再只认 Authorization/token 等名字）。
    ("curl -H 凭据头", re.compile(
        r"(?i)\bcurl\b[^\n]*?(?:--header(?:=|\s+)|-H(?:=|\s+|(?=\S)))\s*"
        r"\"[A-Za-z][A-Za-z0-9_-]*\s*:\s*([^\"\r\n]{8,})\"")),
    ("curl -H 凭据头", re.compile(
        r"(?i)\bcurl\b[^\n]*?(?:--header(?:=|\s+)|-H(?:=|\s+|(?=\S)))\s*"
        r"'[A-Za-z][A-Za-z0-9_-]*\s*:\s*([^'\r\n]{8,})'")),
    ("curl -H 凭据头", re.compile(
        r"(?i)\bcurl\b[^\n]*?(?:--header(?:=|\s+)|-H(?:=|\s+|(?=\S)))\s*"
        r"[A-Za-z][A-Za-z0-9_-]*\s*:\s*([^\s'\"]{8,})")),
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
    # MY_HEADER=X-Custom-Auth: <高熵> / 任意 *_HEADER = "Header-Name: value"
    ("头变量中的头值", re.compile(
        r"(?i)\b[A-Za-z0-9_]+_header\s*[:=]\s*['\"]?[A-Za-z0-9_-]+\s*:\s*"
        r"([^\s'\"<>]{8,})")),
    # Python 环境变量下标赋值：os.environ["GITEE_TOKEN"] = "<PAT>"
    ("环境变量下标赋值", re.compile(
        r"(?i)(?:os\.)?environ\s*\[\s*['\"][A-Za-z0-9_]*"
        r"(?:token|api[_-]?key|secret|passw(?:or)?d|credential|authorization)"
        r"[A-Za-z0-9_]*['\"]\s*\]\s*[:=]\s*['\"]([^'\"]{8,})['\"]")),
    # Python 注解赋值：GITEE_TOKEN: str = "<PAT>" / self.token: Optional[str] = ...
    ("注解赋值", re.compile(
        _CRED_NAME + r"\s*:\s*(?:str|Optional\[str\]|[A-Za-z_][A-Za-z0-9_\[\]., |]{0,40})"
        r"\s*=\s*['\"]([^'\"]{8,})['\"]")),
    # OpenSSH / PEM 私钥头
    ("私钥头", re.compile(
        r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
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
    # 既有公开测试/文档里的精确假夹具值（只列精确值，不做通配）
    "abcdefghijklmn",
    "q-ak=x&q-header-list=host",
    "do-not-touch",
    "your_personal_access_token",
    "embedded",
    "embedded-pass",
}

#: 既有测试源码里的精确假 UUID 夹具值限定在对应测试文件内豁免；同值写到其它
#: 文件（例如该测试自己构造的临时 leak.py）仍然按凭据命中。
_FILE_SCOPED_PLACEHOLDERS: dict[str, set[str]] = {
    "test_platform.py": {
        "-".join(["12345678", "1234", "4123", "8123", "123456789012"]),
    },
    "test_stats.py": {
        "-".join(["ffffffff", "0000", "4000", "8000", "000000000001"]),
    },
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
        if re.fullmatch(r"your[_-][a-z0-9_-]*(?:token|secret|key|password|pat)[a-z0-9_-]*",
                        low):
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


def _skip_bare_userinfo(hit: str) -> bool:
    """无冒号 userinfo：只认高熵（含字母+数字且长度≥16），避免误伤普通用户名。"""
    if _skip_url_credential(hit):
        return True
    if len(hit) < 16 or not (any(c.isdigit() for c in hit) and any(c.isalpha() for c in hit)):
        return True
    return False


_UUID_NON_SECRET_KEYS = {
    "id", "uuid", "guid", "request_id", "requestid", "trace_id", "traceid",
    "span_id", "spanid", "correlation_id", "event_id", "run_id", "job_id",
    "build_id", "session_id", "file_id", "dir_id", "message_id", "user_id",
    "order_id", "document_id", "node_id", "device_id", "client_id",
    "instance_id", "parent_id", "root_id", "group_id", "task_id", "ticket_id",
    "upload_id", "object_id", "entity_id",
    # Provenance/reuse ledgers bind historical transaction identifiers
    # (e.g. txn_id of an archived raw response), never credentials.
    "txn_id", "transaction_id", "source_txn_id", "original_txn_id",
    "raw_path", "original_raw_path", "trace_path", "original_trace_rel",
    # Public official web pages (frozen raw evidence) use HTML data-* attributes
    # to carry page-control GUIDs; these are markup identifiers, not credentials.
    "data-value", "data-id", "data-uuid",
}


def _uuid_is_non_secret_context(line: str, hit: str) -> bool:
    """L-01：UUID 按字段/变量语境判定。

    设计取舍：`token/secret/key/auth/password` 等凭据字段/赋值语境 → 高置信命中；
    `id/request_id/trace_id/span_id/uuid` 等标识符语境 → 不当作凭据（即使值恰为
    UUID 形态真实 token，也不在此处识别；真实凭据应使用专用 token 字段/文件）。
    无任何字段上下文时保持兼容：普通赋值（如既有测试 `T = "<uuid>"`）仍命中。
    """
    keys = re.findall(
        r"""(?i)(?:["']([A-Za-z_][A-Za-z0-9_-]*)["']|([A-Za-z_][A-Za-z0-9_-]*))\s*[:=]""",
        line)
    flat = [a or b for a, b in keys]
    flat += re.findall(
        r"""(?i)\[\s*["']([A-Za-z_][A-Za-z0-9_]*)["']\s*\]\s*[:=]""", line)
    if not flat:
        return False
    if any(re.search(r"(?i)(?:token|secret|key|auth|password|passwd|credential)", k)
           for k in flat):
        return False
    return any(k.lower() in _UUID_NON_SECRET_KEYS for k in flat)


_HEADER_NAME_RE = re.compile(
    r"(?i)(?:authorization|proxy-authorization|x-[a-z0-9-]+)")
_HEADER_SCHEMES = {"bearer", "basic", "token", "apikey", "api-key", "digest"}

#: R-02：常见良性请求头按头名明确排除“高熵=凭据”的启发式；仅保留显式认证 scheme
#: （如极少数 User-Agent: Bearer <token>）的兜底命中，避免把 product/version UA 当 token。
_HEADER_BENIGN_NAMES = {
    "accept", "accept-charset", "accept-encoding", "accept-language", "accept-ranges",
    "age", "allow", "cache-control", "connection", "content-disposition",
    "content-encoding", "content-language", "content-length", "content-location",
    "content-md5", "content-range", "content-type", "date", "etag", "expect",
    "expires", "from", "host", "if-match", "if-modified-since", "if-none-match",
    "if-range", "if-unmodified-since", "last-modified", "location", "max-forwards",
    "pragma", "range", "referer", "referrer", "retry-after", "server", "te",
    "trailer", "transfer-encoding", "upgrade", "user-agent", "vary", "via",
    "warning", "x-request-id", "x-correlation-id", "x-trace-id", "x-span-id",
    "x-client-id", "x-frame-options", "x-content-type-options", "x-xss-protection",
    "x-powered-by", "x-cache", "x-cache-hits", "x-served-by", "x-timer",
    "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
    "x-github-request-id", "x-amz-request-id",
}
_HEADER_SENSITIVE_PARTS = (
    "auth", "token", "key", "secret", "password", "passwd", "credential",
    "signature", "session", "cookie",
)


def _header_name_is_benign(name: str) -> bool:
    return name.strip().lower() in _HEADER_BENIGN_NAMES


def _header_name_is_sensitive(name: str) -> bool:
    low = name.strip().lower()
    if low in _HEADER_BENIGN_NAMES:
        return False
    return any(part in low for part in _HEADER_SENSITIVE_PARTS)


def _alpha_hyphen_token(value: str) -> bool:
    """R2：敏感头名下的纯字母+连字符高熵值（如 abcd-efgh-ijkl-mnop-qrst）。"""
    if len(value) < 16:
        return False
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+){2,}", value):
        return False
    return sum(1 for c in value if c.isalpha()) >= 16


def _explicit_scheme_secret(value: str) -> bool:
    """只看显式认证 scheme（Bearer/Basic/token/ApiKey/Digest），用于良性头兜底。"""
    parts = value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() not in _HEADER_SCHEMES:
        return False
    payload = parts[1].strip().strip("'\"")
    if _is_placeholder_secret(payload) or "://" in payload:
        return False
    if re.fullmatch(
            r"[A-Z][A-Z0-9_]*(?:TOKEN|SECRET|KEY|PASSWORD|PASSWD|CREDENTIAL)", payload):
        return False
    return (len(payload) >= 8 and any(c.isalnum() for c in payload)
            and not payload.startswith(("$", "%", "{", "<")))


def _header_name_from_match(text: str) -> str | None:
    """从完整正则匹配文本里取 Header-Name（支持 curl -H 与 *_HEADER 变量两种来源）。"""
    for pat in (
        re.compile(r"(?i)\b[A-Za-z0-9_]+_header\s*[:=]\s*['\"]?([A-Za-z][A-Za-z0-9_-]*)\s*:\s*"),
        re.compile(r"(?i)(?:--header(?:=|\s+)|-H(?:=|\s+|(?=\S)))\s*['\"]?"
                   r"([A-Za-z][A-Za-z0-9_-]*)\s*:\s*"),
    ):
        m = pat.search(text)
        if m:
            return m.group(1)
    return None


def _header_match_is_secret(full_text: str, hit: str) -> bool:
    """R-02/R2：先按 header 名判断良性/敏感，再做值级判定。"""
    name = _header_name_from_match(full_text)
    if not name:
        return _header_value_is_secret(hit)
    if _header_name_is_benign(name):
        value = hit.strip()
        m = re.match(r"(?i)^[a-z][a-z0-9-]*\s*:\s*(.+)$", value)
        if m:
            value = m.group(1).strip()
        return _explicit_scheme_secret(value)
    if _header_name_is_sensitive(name):
        return _header_value_is_secret(hit, sensitive_name=True)
    return _header_value_is_secret(hit)


def _header_value_is_secret(hit: str, *, sensitive_name: bool = False) -> bool:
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
        rest = value.split(":", 1)[1].strip() if ":" in value else value.split(None, 1)[1].strip()
        return _header_value_is_secret(rest, sensitive_name=sensitive_name)
    # MY_HEADER="X-Custom-Auth: <高熵>" / 任意 Header-Name: value
    m = re.match(r"(?i)^([a-z][a-z0-9-]*)\s*:\s*(.+)$", value)
    if m:
        payload = m.group(2).strip()
        if _is_placeholder_secret(payload):
            return False
        child_sensitive = sensitive_name or _header_name_is_sensitive(m.group(1))
        if _header_name_is_benign(m.group(1)):
            return _explicit_scheme_secret(payload)
        return _header_value_is_secret(payload, sensitive_name=child_sensitive)
    parts = value.split(None, 1)
    if len(parts) == 2:
        scheme, payload = parts[0].lower(), parts[1].strip().strip("'\"")
        if scheme not in _HEADER_SCHEMES:
            return False
        return _explicit_scheme_secret(value)
    if sensitive_name and _alpha_hyphen_token(value):
        return True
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


def _is_private_key_name(name: str) -> bool:
    low = name.lower()
    return low.startswith(("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")) or low == ".netrc"


def _decode_scan_text(raw: bytes) -> tuple[str | None, str | None]:
    """严格解码：BOM UTF-16/32、UTF-8；失败才尝试严格 GBK 文本回退。"""
    enc = None
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        enc = "utf-32"
    elif raw.startswith(codecs.BOM_UTF8):
        enc = "utf-8-sig"
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        enc = "utf-16"
    if enc is not None:
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            return None, f"{enc} 解码失败"
        if "\x00" in text:
            return None, "解码文本含 NUL"
        return text, None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        for fallback in ("gb18030", "gbk"):
            try:
                text = raw.decode(fallback)
                break
            except UnicodeDecodeError:
                text = None
        if text is None:
            return None, "既非严格 UTF-8 也非 GBK 文本"
    if "\x00" in text or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text):
        return None, "文本含 NUL/控制字节（疑似二进制或无 BOM UTF-16）"
    return text, None


def _iter_logical_lines(text: str):
    """合并 shell 续行（行尾反斜杠 + 换行），保留起始物理行号。"""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        start = i + 1
        buf = lines[i]
        while i + 1 < len(lines) and buf.rstrip().endswith("\\"):
            buf = buf.rstrip()[:-1] + " " + lines[i + 1].lstrip()
            i += 1
        yield start, buf
        i += 1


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
        skip_dirs = {".git", "__pycache__", ".pytest_cache", ".pytest_tmp", ".test_tmp", ".iia_traces",
                     "cache", "reports", "_sync_conflicts"}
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
        # H-06：不再按 2MB 静默跳过；scan_file 对超大文件按 fail-closed 处理，
        # 与上传前扫描（remote_sync.scan_upload_secrets）共用同一语义。
        keep.append(p)
    return keep


def scan_file(p: Path) -> list[tuple[int, str, str]]:
    """返回 [(行号, 命中类型, 该行片段)]。"""
    # H-07：私钥/凭据类文件名本身即拒绝（不依赖内容命中）。
    if _is_private_key_name(p.name):
        return [(1, "敏感文件名", "[命中内容已脱敏]")]
    try:
        raw = p.read_bytes()
    except OSError:
        return [(1, "无法扫描", "[文件不可读，按 fail-closed 拒绝]")]
    if len(raw) > 64 * 1024 * 1024:
        return [(1, "无法扫描", "[文件过大，按 fail-closed 拒绝]")]
    text, decode_error = _decode_scan_text(raw)
    if text is None:
        return [(1, "无法扫描", f"[{decode_error}，按 fail-closed 拒绝]")]
    found = []
    for i, line in _iter_logical_lines(text):
        # 0) 硬禁用片段：连前缀都不许（v48）
        for frag in FORBIDDEN_FRAGMENTS:
            if frag in line:
                found.append((i, "禁用片段", "[命中内容已脱敏]"))
                break
        if found and found[-1][0] == i:
            continue
        # 明显是注释里讲「这是假 token」的行，交给 ALLOWED 决定，不在这里特判
        for label, pat in PATTERNS:
            for m in pat.finditer(line):
                # `对象存储签名` 这条**没有捕获组**（它匹配的是关键字本身，
                # 不是某个值）。不带 `m.groups()` 判断的话，`m.group(1)` 会直接
                # 抛 IndexError——而抛在 `check()` 里就是整个闸门崩掉。
                hit = m.group(1) if m.groups() else m.group(0)
                if hit in ALLOWED:
                    continue
                if _is_placeholder_secret(hit):
                    continue
                if hit in _FILE_SCOPED_PLACEHOLDERS.get(p.name, set()):
                    continue
                # 既有 test_backtest 用 write_text 写一段「待检代码样例」；仅这个精确
                # 假值 + 该测试写入上下文豁免（普通文件中的同值仍命中，见该测试）。
                if hit == "abcdefghijklmnop" and "write_text(" in line:
                    continue
                if label == "UUID 形态凭据" and _uuid_is_non_secret_context(line, hit):
                    continue
                # 明显的非凭据：元数据字段名/URL 值/中文说明/环境变量引用/占位符。
                if label == "token 赋值字面量" and _skip_token_literal(m, hit, unquoted=False):
                    continue
                if label == "token 赋值（未加引号）" and _skip_token_literal(m, hit, unquoted=True):
                    continue
                if label == "注解赋值" and _skip_token_literal(m, hit, unquoted=False):
                    continue
                if label == "URL 内嵌凭据" and _skip_url_credential(hit):
                    continue
                if label == "URL 无冒号凭据" and _skip_bare_userinfo(hit):
                    continue
                if label == "环境变量下标赋值" and not _secret_like_value(hit):
                    continue
                if label in ("Authorization 头（未加引号）", "curl 凭据参数", "netrc 密码"):
                    # A dict field named ``reuse_authorization`` whose value is
                    # a Python expression (capture.get(...)) is provenance
                    # metadata, not an HTTP Authorization header.  Real
                    # credential headers are literals/tokens without code
                    # punctuation, so only skip expression-shaped matches.
                    if label == "Authorization 头（未加引号）" and any(
                            x in hit for x in ("(", ")", "[", "]", ".")):
                        continue
                    if not _secret_like_value(hit):
                        continue
                if label in ("头变量值", "头变量值（未加引号）", "头变量中的头值",
                             "curl -H 凭据头"):
                    if not _header_match_is_secret(m.group(0), hit):
                        continue
                # 允许占位符/环境变量引用
                if hit.startswith(("$", "%", "{")) or hit.upper() in {"LIXINGER_TOKEN", "TOKEN"}:
                    continue
                # H-07：不再整行豁免；snippet 固定脱敏，避免二次泄漏（M-08）。
                found.append((i, label, "[命中内容已脱敏]"))
                break
    return found


def check() -> list[str]:
    global FORBIDDEN_FRAGMENTS
    FORBIDDEN_FRAGMENTS = _load_forbidden_fragments()
    problems: list[str] = []
    for p in tracked_files():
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
