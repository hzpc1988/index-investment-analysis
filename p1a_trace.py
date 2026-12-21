# -*- coding: utf-8 -*-
"""v464 P1a（v465 HTTP 加固）：逐请求 HTTP 原始回执记录器（独立模块，仅依赖标准库）。

定位：**只做记录器**，不生成 P1a receipt，不覆盖任何结论。由入口调用
``install_from_env()``；当环境变量 ``IIA_P1A_TRACE_DIR`` 非空时，把
``urllib.request.urlopen`` 包成透明记录器：

* 每个请求一行 JSON（``<trace_dir>/transactions-<pid>.jsonl``），原始响应
  wire bytes（含 gzip 压缩原字节）落到 ``<trace_dir>/raw/<uuid>.bin``；
* 不改变调用者行为：成功响应仍可 ``with`` / ``read()`` / 取 ``headers`` /
  ``status`` / ``geturl()``；``HTTPError`` 的 code、headers、body 仍可读；
* 结构化脱敏：请求 JSON 里的 token 等敏感字段删除；query 中敏感参数值替换；
  从不落盘请求头；若响应回显了本次请求的 token/Authorization，则落盘的 raw
  副本改写为脱敏版本并标 ``raw_redacted=true``（``raw_response_sha256`` 仍是
  实际收到的 wire bytes 的哈希，``raw_stored_sha256`` 是落盘文件哈希）；
* ``attempt_index`` 在同一进程内按逻辑请求（method + 脱敏 URL + 脱敏请求体
  hash）连续计数，``is_retry = attempt_index > 1``；
* 多进程安全：每 pid 一个 jsonl，raw 文件 uuid 唯一，追加写；
* ``finalize_trace`` 合并排序、算 canonical hash 与统计，写
  ``p1a_transactions.json``；``verify_trace`` 校验 raw 存在/哈希/canonical
  hash/无 token 泄漏。

边界与限制（如实交代）：

* 只包 ``urllib.request.urlopen``。直接用 ``OpenerDirector.open``、自定义
  ``build_opener(...).open`` 或其他 HTTP 客户端的请求不会被记录。
* ``urlopen`` 跟随的 301/302/303/307/308 跳转记在同一条事务的
  ``redirect_chain``（每跳 ``hop``/``url``/``status``/``location``/``next_url``），
  另有 ``redirect_count`` 与 ``final_url``（成功时取最终 ``resp.geturl()``，
  出错时取报错/最后请求的 URL）。重定向观察器只挂在 ``urllib.request`` 的
  opener 上：默认 opener 与 ``install_opener()`` 安装的 opener 可观察；
  ``urlopen(..., context=...)`` / ``cafile=...`` 会临时新建 opener，那类调用
  只有 ``final_url``，``redirect_chain`` 为空。
* 成功响应按块读入 ``SpooledTemporaryFile``（超过 1 MiB 自动滚到本地临时
  文件），同时增量计算 wire sha256；调用者仍从这个缓冲 ``read()`` / ``with``，
  行为不变；``HTTPError`` body 同样可重读。
* 超过 8 MiB 的响应不再整体载入内存做脱敏/JSON 业务状态解析：流式扫描脱敏
  触发词；无触发时直接把 spool 复制到 raw 文件，并用流式 gzip 解码计算
  decoded sha256；有触发时回退到整体脱敏（此时仍可能占用内存）。这类大响应
  的 ``business_status`` 只按 HTTP 状态判断，记录里标
  ``business_inspection = "skipped_large_body"``，错误消息回退到异常文本。
* 若调用者传入 file-like 的请求体（不常见），记录器不读取它以免改变请求，
  该请求的 ``request_payload_redacted`` 记 null、fingerprint 的 body hash 按空体。
* ``attempt_index`` 是**单进程**计数（跨进程重试不连续）；同一进程内相同逻辑
  请求（即使中间成功过）继续递增，``is_retry`` 只按 ``attempt_index > 1``。
  v465 起另有跨进程稳定的 ``logical_request_id``（由脱敏后的 method + URL +
  body 指纹派生），可用于把多个进程里的同一逻辑请求归并；不改动
  ``attempt_index`` 语义。
* 响应若回显 token，落盘 raw 是脱敏后的副本（gzip 会被重新压缩），不再等于
  wire bytes；相关哈希字段与 ``raw_redacted`` 会明确标出，verify 按落盘哈希校验。
* 记录器自身失败只告警到 stderr，绝不改变调用者的响应/异常。
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import http.client
import io
import json
import os
import pathlib
import re
import string
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Iterable, Mapping

__all__ = [
    "PARSER_VERSION",
    "TRACE_ENV",
    "INDEX_SCHEMA",
    "VERIFY_SCHEMA",
    "TRANSACTION_FIELDS",
    "OPTIONAL_TRANSACTION_FIELDS",
    "REDIRECT_HOP_FIELDS",
    "install_from_env",
    "uninstall",
    "is_installed",
    "infer_source",
    "finalize_trace",
    "verify_trace",
]

PARSER_VERSION = "p1a-trace/1"
TRACE_ENV = "IIA_P1A_TRACE_DIR"
INDEX_SCHEMA = "iia-p1a-trace-index/1"
VERIFY_SCHEMA = "iia-p1a-trace-verification/1"
RAW_DIRNAME = "raw"
REDACTED = "REDACTED"
_REDACTED_HEADER = "[REDACTED_HEADER]"

#: 每条事务记录必备字段（verify_trace 会检查）。
TRANSACTION_FIELDS: tuple[str, ...] = (
    "txn_id", "ts_utc", "process_id", "thread_id", "attempt_index", "source",
    "input_key", "method", "endpoint", "url_path", "query_redacted",
    "request_payload_redacted", "request_fingerprint_sha256", "started_at",
    "ended_at", "duration_ms", "http_status", "business_status", "error_type",
    "error_message_redacted", "response_content_encoding", "raw_response_sha256",
    "raw_response_bytes", "raw_path", "raw_decoded_sha256",
    "decoded_response_bytes", "rate_limit_headers", "is_retry", "page",
    "parser_version", "unit_currency",
)

#: v465 新增字段（可选：v464 的旧记录没有这些字段，verify_trace 不把它们当缺失）。
OPTIONAL_TRANSACTION_FIELDS: tuple[str, ...] = (
    "logical_request_id", "final_url", "redirect_chain", "redirect_count",
    "business_inspection",
)

#: ``redirect_chain`` 每一跳的字段。
REDIRECT_HOP_FIELDS: tuple[str, ...] = ("hop", "url", "status", "location", "next_url")

#: 流式响应缓冲参数（v465）。
_READ_CHUNK_SIZE = 64 * 1024
_SPOOL_MAX_MEMORY = 1024 * 1024
_INSPECT_BODY_LIMIT = 8 * 1024 * 1024

_INSTALL_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    """UTC ISO 时间戳（毫秒精度、Z 结尾，定宽可直接字典序排序）。"""
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(bytes(data or b"")).hexdigest()


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _warn(text: str) -> None:
    """记录器内部失败告警（不抛、不写 stdout；调用方已脱敏）。"""
    try:
        sys.stderr.write(f"[p1a_trace] {text}\n")
    except Exception:  # noqa: BLE001
        pass


def _as_bytes(data: Any) -> bytes:
    if data is None:
        return b""
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, str):
        return data.encode("utf-8", "replace")
    return bytes(data)


def _clean_message(text: Any, limit: int = 1200) -> str:
    if text is None:
        return ""
    s = str(text).replace("\x00", " ")
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > limit:
        s = s[:limit] + "…"
    return s


def _coerce_body_bytes(data: Any) -> bytes | None:
    """把请求体转成 bytes 供观察；不消费 file-like 对象（返回 None）。"""
    if data is None:
        return None
    if isinstance(data, bytes):
        return data
    if isinstance(data, (bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, str):
        return data.encode("utf-8")
    if isinstance(data, (list, tuple)) and all(isinstance(x, (bytes, bytearray)) for x in data):
        try:
            return b"".join(bytes(x) for x in data)
        except Exception:  # noqa: BLE001
            return None
    return None


def _try_parse_json_bytes(data: bytes | None) -> tuple[Any, bool]:
    if not data:
        return None, False
    try:
        return json.loads(data.decode("utf-8-sig")), True
    except Exception:  # noqa: BLE001 - 非 JSON / 非 UTF-8 都不是错误
        return None, False


# ---------------------------------------------------------------------------
# 脱敏
# ---------------------------------------------------------------------------

_SENSITIVE_EXACT = frozenset({
    "token", "accesstoken", "refreshtoken", "idtoken", "authtoken", "bearertoken",
    "secret", "secrets", "clientsecret", "password", "passwd", "pwd", "apikey",
    "key", "authorization", "proxyauthorization", "cookie", "setcookie",
    "credential", "credentials", "signature", "sig", "sign", "sessionid",
    "session", "auth", "apikey", "accesskey", "secretkey",
})
_SENSITIVE_SUFFIXES = ("token", "secret", "secrets", "password", "passwd", "apikey",
                       "accesskey", "privatekey", "secretkey", "credential", "sessionid")


def _norm_key(name: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _is_sensitive_key(name: Any) -> bool:
    """字段/头/query 参数名是否敏感（token、Authorization、api_key…）。"""
    n = _norm_key(name)
    if not n:
        return False
    if n in _SENSITIVE_EXACT:
        return True
    return any(n.endswith(suf) for suf in _SENSITIVE_SUFFIXES)


#: 自由文本里的 Authorization/Proxy-Authorization 头（整段替换，不留头名）。
_AUTH_INLINE_RE = re.compile(
    r"(?i)\b(?:proxy-)?authorization\s*[:=]\s*"
    r"(?:(?:bearer|basic|token|digest)\s+)?[^\s,;\"'<>]+")
#: 自由文本里的 Bearer 凭据。
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+([A-Za-z0-9._~+/=-]{4,})")
#: URL query 中的敏感参数值。
_QUERY_SECRET_RE = re.compile(
    r"(?i)([?&](?:access_?token|refresh_?token|id_?token|token|api_?key|apikey|key|"
    r"secret|password|passwd|signature|sig|auth|authorization)=)([^&#\s\"']*)")
#: 文本化 JSON 里的敏感键值（用于 raw 副本 / 自由文本脱敏）。
_SENSITIVE_JSON_RE = re.compile(
    r"""(?i)(["'](?:access_?token|refresh_?token|id_?token|token|api_?key|apikey|"""
    r"""secret|client_?secret|password|passwd|authorization|proxy-authorization|"""
    r"""cookie|set-cookie)["']\s*:\s*["'])([^"']{1,})(["'])""")
#: URL 里的 userinfo 密码（scheme://user:pass@host）。
_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@/\s]+)@")


def _sorted_secrets(secrets: Iterable[str]) -> list[str]:
    vals = {str(s) for s in (secrets or ()) if isinstance(s, str) and len(s) >= 4}
    return sorted(vals, key=len, reverse=True)


def _add_secret_variants(value: Any, out: set[str]) -> None:
    """把敏感值本身及其 Bearer/URL 编码变体加入 secrets 集（仅内存）。"""
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return
    s = str(value).strip()
    if not s:
        return
    if len(s) >= 4:
        out.add(s)
    low = s.lower()
    for prefix in ("bearer ", "basic ", "token ", "digest "):
        if low.startswith(prefix):
            rest = s[len(prefix):].strip()
            if len(rest) >= 4:
                out.add(rest)
    try:
        unq = urllib.parse.unquote(s)
        if unq != s and len(unq) >= 4:
            out.add(unq)
    except Exception:  # noqa: BLE001
        pass


def _collect_inline_secrets(text: Any, out: set[str]) -> None:
    if not isinstance(text, str) or not text:
        return
    try:
        for m in _BEARER_RE.finditer(text):
            _add_secret_variants(m.group(2), out)
        for m in _AUTH_INLINE_RE.finditer(text):
            tail = m.group(0)
            for sep in (" ", "=", ":"):
                if sep in tail:
                    _add_secret_variants(tail.rsplit(sep, 1)[-1], out)
        for m in _QUERY_SECRET_RE.finditer(text):
            _add_secret_variants(m.group(2), out)
        for m in _USERINFO_RE.finditer(text):
            _add_secret_variants(m.group(2), out)
    except Exception:  # noqa: BLE001
        pass


def _collect_all_strings(value: Any, out: set[str]) -> None:
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        _add_secret_variants(value, out)
    elif isinstance(value, dict):
        for v in value.values():
            _collect_all_strings(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _collect_all_strings(v, out)


def _collect_secrets_from_obj(value: Any, out: set[str]) -> None:
    """遍历 JSON 请求体：敏感键下的值全部收集；普通字符串里内联的凭据也收集。"""
    if isinstance(value, dict):
        for k, v in value.items():
            if _is_sensitive_key(k):
                _collect_all_strings(v, out)
            else:
                _collect_secrets_from_obj(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _collect_secrets_from_obj(v, out)
    elif isinstance(value, str):
        _collect_inline_secrets(value, out)


def _env_secret_values() -> set[str]:
    """从环境变量收集已知敏感值（只用于脱敏/校验，绝不落盘）。

    除 token/secret/password/api_key 等命名的环境变量外，还支持
    ``IIA_P1A_TRACE_SECRETS``（逗号分隔）显式补充待清洗的已知秘密。
    """
    out: set[str] = set()
    try:
        items = list(os.environ.items())
    except Exception:  # noqa: BLE001
        return out
    for k, v in items:
        if not v:
            continue
        if k == "IIA_P1A_TRACE_SECRETS":
            for part in v.split(","):
                part = part.strip()
                if part:
                    _add_secret_variants(part, out)
            continue
        if _is_sensitive_key(k):
            _add_secret_variants(v, out)
    return out


def _redact_text(text: Any, secrets: Iterable[str] = ()) -> str:
    """自由文本脱敏：已知秘密替换、Authorization 头移除、Bearer/query 脱敏。"""
    if text is None:
        return ""
    s = str(text)
    for sec in _sorted_secrets(secrets):
        if sec in s:
            s = s.replace(sec, REDACTED)
    s = _AUTH_INLINE_RE.sub(_REDACTED_HEADER, s)
    s = _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", s)
    s = _QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, s)
    s = _USERINFO_RE.sub(lambda m: f"{m.group(1)}:{REDACTED}@", s)
    return s


def _redact_obj(value: Any, secrets: Iterable[str]) -> Any:
    """JSON 结构脱敏：敏感键整个删除（token 等不留占位），其它值原样保留。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if _is_sensitive_key(k):
                continue
            out[str(k)] = _redact_obj(v, secrets)
        return out
    if isinstance(value, (list, tuple)):
        return [_redact_obj(v, secrets) for v in value]
    if isinstance(value, str):
        return _redact_text(value, secrets)
    return value


_RAW_PLACEHOLDER = b"REDACTED"
_BYTES_SUSPECT_KEYS = (
    b'"token"', b'"access_token"', b'"refresh_token"', b'"id_token"',
    b'"api_key"', b'"apikey"', b'"secret"', b'"password"', b'"cookie"',
    b'"authorization"',
)


def _redact_bytes(data: bytes, secrets: Iterable[str]) -> bytes:
    """对 raw 副本做字节级脱敏（latin-1 往返不改变其它字节）。"""
    if not data:
        return data
    out = data
    for sec in _sorted_secrets(secrets):
        sb = sec.encode("utf-8", "ignore")
        if len(sb) >= 4 and sb in out:
            out = out.replace(sb, _RAW_PLACEHOLDER)
    low = out.lower()
    suspicious = (b"authorization" in low or b"bearer " in low
                  or any(k in low for k in _BYTES_SUSPECT_KEYS))
    if suspicious:
        text = out.decode("latin-1")
        new = _AUTH_INLINE_RE.sub(_REDACTED_HEADER, text)
        new = _BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED}", new)
        new = _SENSITIVE_JSON_RE.sub(lambda m: m.group(1) + REDACTED + m.group(3), new)
        new = _QUERY_SECRET_RE.sub(lambda m: m.group(1) + REDACTED, new)
        new = _USERINFO_RE.sub(lambda m: f"{m.group(1)}:{REDACTED}@", new)
        if new != text:
            out = new.encode("latin-1")
    return out if out != data else data


def _maybe_decode_gzip(raw: bytes, content_encoding: str) -> bytes | None:
    if not raw:
        return None
    enc = (content_encoding or "").lower()
    if raw[:2] != b"\x1f\x8b" and "gzip" not in enc:
        return None
    try:
        return gzip.decompress(raw)
    except Exception:  # noqa: BLE001 - 坏 gzip 不阻断记录
        return None


def _sanitize_raw(raw: bytes, content_encoding: str,
                  secrets: Iterable[str]) -> tuple[bytes, bytes | None, bool]:
    """返回 (落盘 raw 字节, 解压后的落盘字节或 None, 是否改写过)。"""
    decoded = _maybe_decode_gzip(raw, content_encoding)
    if decoded is not None:
        clean_decoded = _redact_bytes(decoded, secrets)
        raw_dirty = _redact_bytes(raw, secrets) != raw
        if clean_decoded != decoded or raw_dirty:
            # 改写后的 gzip 是脱敏解码内容的重压缩，不再是 wire bytes。
            return gzip.compress(clean_decoded, mtime=0), clean_decoded, True
        return raw, decoded, False
    clean_raw = _redact_bytes(raw, secrets)
    return clean_raw, None, clean_raw != raw


# ---------------------------------------------------------------------------
# 重定向链 / URL 脱敏（v465）
# ---------------------------------------------------------------------------

def _logical_request_id(fingerprint: str) -> str:
    """跨进程稳定的逻辑请求 id：由脱敏 method + URL + body 的指纹派生。"""
    fp = str(fingerprint or "")
    return f"lreq-{fp}" if fp else ""


def _url_for_trace(url: Any, secrets: Iterable[str] = ()) -> str:
    """返回可落盘的 URL：敏感 query 参数值替换为 REDACTED，再做自由文本脱敏。"""
    if url is None:
        return ""
    try:
        s = str(url).strip()
    except Exception:  # noqa: BLE001
        return ""
    if not s:
        return ""
    cleaned = s
    try:
        parts = urllib.parse.urlsplit(s)
        query = parts.query
        if query:
            pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
            if any(_is_sensitive_key(k) for k, _ in pairs):
                pairs = [(k, REDACTED if _is_sensitive_key(k) else v) for k, v in pairs]
                parts = parts._replace(query=urllib.parse.urlencode(pairs))
                cleaned = urllib.parse.urlunsplit(parts)
    except Exception:  # noqa: BLE001
        cleaned = s
    return _redact_text(cleaned, secrets)


def _resolve_redirect_target(base_url: str, location: str) -> str:
    """按 stdlib ``HTTPRedirectHandler`` 的规则解析 Location（只用于记录，不参与发请求）。"""
    if not location:
        return ""
    try:
        urlparts = urllib.parse.urlparse(location)
        if urlparts.scheme not in ("http", "https", "ftp", ""):
            return ""
        if not urlparts.path and urlparts.netloc:
            urlparts = urlparts._replace(path="/")
        quoted = urllib.parse.quote(urllib.parse.urlunparse(urlparts),
                                    encoding="iso-8859-1", safe=string.punctuation)
        return urllib.parse.urljoin(base_url, quoted)
    except Exception:  # noqa: BLE001
        try:
            return urllib.parse.urljoin(base_url, location)
        except Exception:  # noqa: BLE001
            return ""


# ---------------------------------------------------------------------------
# URL / 请求体解析（source、input_key、page）
# ---------------------------------------------------------------------------

def infer_source(url: str | urllib.request.Request) -> str:
    """按 URL 推断 source（v464 与 lead 约定的取值）。"""
    try:
        full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
        parts = urllib.parse.urlsplit(full)
        host = (parts.hostname or "").lower()
        path = (parts.path or "").lower()
    except Exception:  # noqa: BLE001
        return "unknown"
    if host == "open.lixinger.com":
        if "tracking-fund" in path:
            return "lixinger_tracking"
        if re.search(r"/index/fs(?:/|$)", path):
            return "lixinger_fs"
        if re.search(r"/index/fundamental(?:/|$)", path):
            return "lixinger_index"
        if re.search(r"/index(?:/|$)", path):
            return "lixinger_meta"
        if re.search(r"/fund(?:/|$)", path):
            return "lixinger_fund"
        return "unknown"
    if host == "query.sse.com.cn":
        if "commonsoaquery" in path:
            return "candidate_b_sse"
        if "commonquery" in path:
            return "sse_shares"
        return "unknown"
    if host == "yunhq.sse.com.cn":
        return "sse_eod"
    if host == "fund.szse.cn":
        return "szse_shares"
    if host == "www.szse.cn":
        if "/api/report/showreport/data" in path:
            return "candidate_b_szse"
        if "/api/market/ssjjhq/gethistorydata" in path:
            return "szse_eod"
        return "unknown"
    if host.endswith("gtimg.cn"):
        return "tencent_daily"
    if host == "api.fund.eastmoney.com":
        if "/f10/lsjz" in path:
            return "eastmoney_nav"
        return "unknown"
    if host in ("fundf10.eastmoney.com", "fund.eastmoney.com"):
        return "eastmoney_fee"
    if host == "csindex.com.cn" or host.endswith(".csindex.com.cn"):
        return "candidate_b_csindex"
    return "unknown"


def _extract_input_key(url: str,
                       payload: Any = None) -> str:
    """input_key：JSON 体 stockCodes[0]/stockCode/code/indexCode → URL query
    code/stockCode/indexCode（及同类 ETF 代码参数）→ 路径（CSIndex/SSE EOD
    的最后一段、东财 HTML 的 *_<code>.html）→ ""。"""
    if isinstance(payload, Mapping):
        codes = payload.get("stockCodes")
        if isinstance(codes, (list, tuple)):
            for item in codes:
                if isinstance(item, (str, int, float)) and not isinstance(item, bool):
                    s = str(item).strip()
                    if s:
                        return s
                elif isinstance(item, Mapping):
                    for key in ("stockCode", "code"):
                        v = item.get(key)
                        if isinstance(v, (str, int, float)) and str(v).strip():
                            return str(v).strip()
        elif isinstance(codes, (str, int, float)) and not isinstance(codes, bool):
            s = str(codes).strip()
            if s:
                return s
        for key in ("stockCode", "code", "indexCode"):
            v = payload.get(key)
            if isinstance(v, (str, int, float)) and not isinstance(v, bool):
                s = str(v).strip()
                if s:
                    return s
    try:
        parts = urllib.parse.urlsplit(str(url))
        pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except Exception:  # noqa: BLE001
        return ""
    qmap: dict[str, str] = {}
    for k, v in pairs:
        lk = str(k).lower()
        if lk not in qmap and str(v).strip():
            qmap[lk] = str(v).strip()
    for key in ("code", "stockcode", "indexcode", "fundcode", "txtdm"):
        if key in qmap:
            return qmap[key]
    # 腾讯 K 线：param=sh510300,day,start,end,30
    m = re.match(r"(?i)^(?:sh|sz)?(\d{6})\b", qmap.get("param", ""))
    if m:
        return m.group(1)
    try:
        path = parts.path or ""
        segs = [urllib.parse.unquote(s) for s in path.split("/") if s]
    except Exception:  # noqa: BLE001
        segs = []
    if not segs:
        return ""
    last = segs[-1]
    # 东财 HTML 页：jbgk_510300.html / jjfl_510300.html / tsdata_510300.html 等
    if re.search(r"\.html?$", last, re.I):
        m = re.search(r"(?<!\d)(\d{6})(?!\d)", last)
        if m:
            return m.group(1)
    return last


_PAGE_KEYS = (
    "page", "pageno", "pagenum", "pageindex", "pagenumber", "page_no",
    "page_num", "page_index", "pagehelp.pageno", "pagehelp.pagenum",
    "pagehelp.pageindex", "pagination.pageno", "pagination.page",
    "pageinfo.pagenum", "pageinfo.page",
)


def _normalize_page(value: Any) -> Any:
    if value is None or isinstance(value, bool) or isinstance(value, (dict, list, tuple, set)):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    s = str(value).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+", s):
        return int(s)
    return s


def _page_from_mapping(obj: Any) -> Any:
    if not isinstance(obj, Mapping):
        return None
    lower: dict[str, Any] = {}
    for k, v in obj.items():
        lower[str(k).lower()] = v
    for key in _PAGE_KEYS:
        if key in lower:
            got = _normalize_page(lower[key])
            if got is not None:
                return got
    for container in ("page", "pagehelp", "pagination", "pageinfo", "page_details", "pagedata"):
        sub = lower.get(container)
        if isinstance(sub, Mapping):
            got = _page_from_mapping(sub)
            if got is not None:
                return got
    return None


def _extract_page(query: str, payload: Any) -> Any:
    """尽量从 JSON 请求体或 URL query 提取页码；提不到返回 None。"""
    got = _page_from_mapping(payload)
    if got is not None:
        return got
    try:
        pairs = urllib.parse.parse_qsl(query or "", keep_blank_values=True)
    except Exception:  # noqa: BLE001
        pairs = []
    lm: dict[str, str] = {}
    for k, v in pairs:
        lk = str(k).lower()
        if lk not in lm:
            lm[lk] = str(v)
    for key in _PAGE_KEYS:
        if key in lm:
            got = _normalize_page(lm[key])
            if got is not None:
                return got
    return None


# ---------------------------------------------------------------------------
# HTTP 响应缓冲代理
# ---------------------------------------------------------------------------

def _header_items(headers: Any) -> list[tuple[str, str]]:
    if headers is None:
        return []
    out: list[tuple[str, str]] = []
    try:
        for k, v in headers.items():
            out.append((str(k), str(v)))
    except Exception:  # noqa: BLE001
        return []
    return out


def _ci_header(headers: Any, name: str, default: str = "") -> str:
    if headers is None:
        return default
    try:
        val = headers.get(name)
        if val is not None:
            return str(val)
    except Exception:  # noqa: BLE001
        pass
    want = name.lower()
    for k, v in _header_items(headers):
        if k.lower() == want:
            return v
    return default


def _is_rate_limit_header(name: str) -> bool:
    n = name.lower()
    return (n in ("retry-after", "x-retry-after", "ratelimit", "x-ratelimit",
                  "x-rate-limit")
            or n.startswith("ratelimit-") or n.startswith("x-ratelimit-")
            or n.startswith("x-rate-limit-"))


def _rate_limit_headers(headers: Any, secrets: Iterable[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in _header_items(headers):
        if _is_rate_limit_header(k):
            out[k] = _redact_text(v, secrets)
    return out


def _response_status(resp: Any) -> int | None:
    for attr in ("status", "code"):
        try:
            v = getattr(resp, attr, None)
        except Exception:  # noqa: BLE001
            v = None
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    try:
        v = resp.getcode()
        if isinstance(v, int) and not isinstance(v, bool):
            return v
    except Exception:  # noqa: BLE001
        pass
    return None


# ---------------------------------------------------------------------------
# 重定向链观察（v465）
# ---------------------------------------------------------------------------

class _RequestTraceContext:
    """单次 ``urlopen`` 调用的重定向观察上下文（挂在 thread-local 栈顶）。"""

    def __init__(self, request_url: Any, secrets: Iterable[str]) -> None:
        self._secrets = set(secrets or ())
        self.initial_url = _url_for_trace(request_url, self._secrets)
        self.current_url = self.initial_url
        self.hops: list[dict[str, Any]] = []

    def record(self, req: Any, code: Any, headers: Any) -> None:
        try:
            raw_url = str(getattr(req, "full_url", "") or "")
        except Exception:  # noqa: BLE001
            raw_url = ""
        if not raw_url:
            raw_url = self.current_url
        try:
            status: Any = int(code)
        except Exception:  # noqa: BLE001
            status = code
        try:
            location_raw = str(_ci_header(headers, "location")
                               or _ci_header(headers, "uri") or "").strip()
        except Exception:  # noqa: BLE001
            location_raw = ""
        next_raw = _resolve_redirect_target(raw_url, location_raw) if location_raw else ""
        hop = {
            "hop": len(self.hops) + 1,
            "url": _url_for_trace(raw_url, self._secrets),
            "status": status,
            "location": _url_for_trace(location_raw, self._secrets) if location_raw else "",
            "next_url": _url_for_trace(next_raw, self._secrets) if next_raw else "",
        }
        self.hops.append(hop)
        if hop["next_url"]:
            self.current_url = hop["next_url"]

    def snapshot_chain(self) -> list[dict[str, Any]]:
        return [dict(h) for h in self.hops]


_TRACE_LOCAL = threading.local()


def _request_trace_stack() -> list[_RequestTraceContext]:
    stack = getattr(_TRACE_LOCAL, "stack", None)
    if stack is None:
        stack = []
        _TRACE_LOCAL.stack = stack
    return stack


def _current_request_trace() -> _RequestTraceContext | None:
    try:
        stack = getattr(_TRACE_LOCAL, "stack", None)
        if stack:
            return stack[-1]
    except Exception:  # noqa: BLE001
        pass
    return None


def _begin_request_trace(meta: Mapping[str, Any]) -> _RequestTraceContext | None:
    try:
        initial = meta.get("request_url") or meta.get("endpoint") or ""
        ctx = _RequestTraceContext(initial, meta.get("secrets") or ())
        _request_trace_stack().append(ctx)
        return ctx
    except Exception as exc:  # noqa: BLE001
        _warn(f"request trace context failed: {type(exc).__name__}")
        return None


def _end_request_trace(ctx: _RequestTraceContext | None) -> dict[str, Any]:
    snapshot: dict[str, Any] = {"redirect_chain": [], "current_url": ""}
    if ctx is None:
        return snapshot
    try:
        snapshot["redirect_chain"] = ctx.snapshot_chain()
        snapshot["current_url"] = ctx.current_url
    except Exception:  # noqa: BLE001
        pass
    try:
        stack = getattr(_TRACE_LOCAL, "stack", None) or []
        for i in range(len(stack) - 1, -1, -1):
            if stack[i] is ctx:
                del stack[i]
                break
    except Exception:  # noqa: BLE001
        pass
    return snapshot


class _RedirectObserver(urllib.request.BaseHandler):
    """排在 ``HTTPRedirectHandler`` 之前的旁路观察者：只记录，不消费响应。"""

    handler_order = 100

    def _observe(self, req, fp, code, msg, headers):
        try:
            ctx = _current_request_trace()
            if ctx is not None:
                ctx.record(req, code, headers)
        except Exception:  # noqa: BLE001 - 记录器失败绝不改变调用者行为
            pass
        return None

    http_error_301 = _observe
    http_error_302 = _observe
    http_error_303 = _observe
    http_error_307 = _observe
    http_error_308 = _observe


_REDIRECT_OBSERVER = _RedirectObserver()


def _attach_redirect_observer(opener: Any) -> None:
    try:
        if getattr(opener, "_iia_p1a_redirect_observer", None) is _REDIRECT_OBSERVER:
            return
        opener.add_handler(_REDIRECT_OBSERVER)
        setattr(opener, "_iia_p1a_redirect_observer", _REDIRECT_OBSERVER)
    except Exception as exc:  # noqa: BLE001
        _warn(f"redirect observer attach failed: {type(exc).__name__}")


def _ensure_redirect_observer_installed() -> None:
    """确保 ``urlopen`` 将使用的全局 opener 带有重定向观察者。"""
    with _INSTALL_LOCK:
        opener = getattr(urllib.request, "_opener", None)
        if opener is None:
            opener = urllib.request.build_opener()
            urllib.request._opener = opener
        _attach_redirect_observer(opener)


def _exception_url(exc: BaseException) -> str:
    """取异常里记录的请求 URL（HTTPError.geturl()，退而求其次 url/filename）。"""
    try:
        getter = getattr(exc, "geturl", None)
        if callable(getter):
            val = getter()
            if val:
                return str(val)
    except Exception:  # noqa: BLE001
        pass
    for attr in ("url", "filename"):
        try:
            val = getattr(exc, attr, None)
        except Exception:  # noqa: BLE001
            val = None
        if isinstance(val, str) and val:
            return val
    return ""


def _final_url_from_exception(exc: BaseException, snapshot: Mapping[str, Any],
                              secrets: Iterable[str]) -> str:
    raw = _exception_url(exc)
    if raw:
        return _url_for_trace(raw, secrets)
    return str(snapshot.get("current_url") or "")


# ---------------------------------------------------------------------------
# 流式响应捕获 / 增量哈希（v465）
# ---------------------------------------------------------------------------

class _SpooledBodyFile(tempfile.SpooledTemporaryFile):
    """SpooledTemporaryFile，但未显式 close 而被回收时静默关闭、不告警。"""

    def __del__(self):
        try:
            if not self.closed:
                self.close()
        except Exception:  # noqa: BLE001
            pass


class _CapturedBody:
    """按块读入的原始响应体：spooled 临时文件 + 读取时增量算出的 sha256。"""

    def __init__(self, spool: Any, *, wire_sha256: str, wire_bytes: int) -> None:
        self.spool = spool
        self.wire_sha256 = wire_sha256
        self.wire_bytes = wire_bytes

    @classmethod
    def from_bytes(cls, data: Any) -> "_CapturedBody":
        raw = _as_bytes(data)
        spool = _SpooledBodyFile(max_size=_SPOOL_MAX_MEMORY, mode="w+b")
        if raw:
            spool.write(raw)
        spool.seek(0)
        return cls(spool, wire_sha256=_sha256_hex(raw), wire_bytes=len(raw))

    def rewind(self) -> None:
        try:
            self.spool.seek(0)
        except Exception:  # noqa: BLE001
            pass

    def materialize(self) -> bytes:
        self.rewind()
        data = self.spool.read()
        self.rewind()
        return _as_bytes(data)

    def close(self) -> None:
        try:
            self.spool.close()
        except Exception:  # noqa: BLE001
            pass


def _capture_stream(stream: Any) -> tuple[_CapturedBody, BaseException | None]:
    """按块读取 ``stream``（成功响应或 HTTPError body），不整体载入内存。"""
    spool = _SpooledBodyFile(max_size=_SPOOL_MAX_MEMORY, mode="w+b")
    hasher = hashlib.sha256()
    total = 0
    read_exc: BaseException | None = None

    def _take(chunk: Any) -> None:
        nonlocal total
        if isinstance(chunk, memoryview):
            chunk = chunk.tobytes()
        elif isinstance(chunk, bytearray):
            chunk = bytes(chunk)
        elif not isinstance(chunk, bytes):
            chunk = _as_bytes(chunk)
        if chunk:
            spool.write(chunk)
            hasher.update(chunk)
            total += len(chunk)

    try:
        chunks = 0
        while True:
            try:
                chunk = stream.read(_READ_CHUNK_SIZE)
            except TypeError as type_exc:
                if chunks:
                    read_exc = type_exc
                    break
                # 极少数自定义响应对象只实现无参 read()：退回一次性读取，保持兼容。
                try:
                    chunk = stream.read()
                except Exception as single_exc:  # noqa: BLE001
                    read_exc = single_exc
                    _take(_partial_bytes(single_exc))
                    break
                _take(chunk)
                break
            except Exception as exc:  # noqa: BLE001 - 保留已读到的字节 + partial
                read_exc = exc
                _take(_partial_bytes(exc))
                break
            if not chunk:
                break
            _take(chunk)
            chunks += 1
    except Exception as exc:  # noqa: BLE001 - 写 spool 失败也要把已读内容保住
        read_exc = read_exc or exc
    finally:
        try:
            spool.seek(0)
        except Exception:  # noqa: BLE001
            pass
    return _CapturedBody(spool, wire_sha256=hasher.hexdigest(), wire_bytes=total), read_exc


def _copy_stream_to_path(spool: Any, target: pathlib.Path) -> tuple[str, int]:
    """把 spool 流式复制到目标文件，同时增量算 sha256；返回 (sha256, bytes)。"""
    hasher = hashlib.sha256()
    total = 0
    try:
        spool.seek(0)
        with open(target, "wb") as out:
            while True:
                chunk = spool.read(_READ_CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)
                total += len(chunk)
    finally:
        try:
            spool.seek(0)
        except Exception:  # noqa: BLE001
            pass
    return hasher.hexdigest(), total


def _redaction_triggers(secrets: Iterable[str]) -> tuple[list[bytes], list[bytes]]:
    """返回 (_redact_bytes 会触发的已知 secret 字节, 小写触发词)。

    与 ``_redact_bytes`` 的触发条件保持一致：命中任一即回退到整体脱敏，
    因此流式扫描只会“多触发”，不会漏掉需要改写的响应。
    """
    secret_needles: list[bytes] = []
    for sec in _sorted_secrets(secrets):
        sb = sec.encode("utf-8", "ignore")
        if len(sb) >= 4:
            secret_needles.append(sb)
    markers = [b"authorization", b"bearer "] + list(_BYTES_SUSPECT_KEYS)
    return secret_needles, markers


def _buffer_has_redaction_trigger(buf: bytes, secret_needles: list[bytes],
                                  markers: list[bytes]) -> bool:
    if not buf:
        return False
    low = buf.lower()
    for marker in markers:
        if marker in low:
            return True
    for needle in secret_needles:
        if needle in buf:
            return True
    return False


def _scan_stream_for_redaction(spool: Any, secrets: Iterable[str]) -> bool:
    """流式扫描 spool 是否含 secret 或 ``_redact_bytes`` 的触发词。"""
    secret_needles, markers = _redaction_triggers(secrets)
    if not secret_needles and not markers:
        return False
    overlap = max(len(x) for x in secret_needles + markers) - 1
    spool.seek(0)
    tail = b""
    try:
        while True:
            chunk = spool.read(_READ_CHUNK_SIZE)
            if not chunk:
                break
            buf = tail + chunk
            if _buffer_has_redaction_trigger(buf, secret_needles, markers):
                return True
            tail = buf[-overlap:] if overlap > 0 else b""
        return False
    finally:
        try:
            spool.seek(0)
        except Exception:  # noqa: BLE001
            pass


def _is_gzip_candidate(captured: _CapturedBody, content_encoding: str) -> bool:
    if "gzip" in (content_encoding or "").lower():
        return True
    try:
        captured.rewind()
        magic = captured.spool.read(2)
    except Exception:  # noqa: BLE001
        magic = b""
    finally:
        captured.rewind()
    return magic == b"\x1f\x8b"


def _scan_gzip_stream(captured: _CapturedBody, secrets: Iterable[str]
                      ) -> tuple[bool, str, int | None, bool]:
    """流式解压 gzip 并增量算 sha256；返回 (ok, sha256, size, needs_redaction)。"""
    spool = captured.spool
    secret_needles, markers = _redaction_triggers(secrets)
    overlap = max((len(x) for x in secret_needles + markers), default=1) - 1
    hasher = hashlib.sha256()
    total = 0
    trigger = False
    try:
        spool.seek(0)
        gz = gzip.GzipFile(fileobj=spool, mode="rb")
        try:
            tail = b""
            while True:
                chunk = gz.read(_READ_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                total += len(chunk)
                buf = tail + chunk
                if not trigger and _buffer_has_redaction_trigger(buf, secret_needles, markers):
                    trigger = True
                tail = buf[-overlap:] if overlap > 0 else b""
        finally:
            try:
                gz.close()
            except Exception:  # noqa: BLE001
                pass
        return True, hasher.hexdigest(), total, trigger
    except Exception:  # noqa: BLE001 - 坏 gzip 与 _maybe_decode_gzip 一样按“无解码体”处理
        return False, "", None, False
    finally:
        try:
            spool.seek(0)
        except Exception:  # noqa: BLE001
            pass


class _BufferedResponse:
    """已完整缓冲的 urllib 响应代理：元数据沿用原响应，读接口走内存/spool 缓冲。"""

    def __init__(self, original: Any, raw: Any) -> None:
        self._original = original
        if isinstance(raw, (bytes, bytearray, memoryview)):
            self._buffer = io.BytesIO(bytes(raw))
        else:
            # v465：SpooledTemporaryFile（大响应自动滚到磁盘）；位置由调用方保证在 0。
            self._buffer = raw
        headers = getattr(original, "headers", None)
        if headers is None:
            try:
                headers = original.info()
            except Exception:  # noqa: BLE001
                headers = None
        self.headers = headers
        self.status = _response_status(original)
        self.code = self.status
        try:
            self.url = original.geturl()
        except Exception:  # noqa: BLE001
            self.url = getattr(original, "url", "")
        try:
            reason = getattr(original, "reason", None)
        except Exception:  # noqa: BLE001
            reason = None
        if reason is None:
            reason = getattr(original, "msg", None)
        self.reason = reason
        self.msg = reason
        self.version = getattr(original, "version", None)

    # -- file-like API -----------------------------------------------------
    def read(self, amt: int | None = None) -> bytes:
        return self._buffer.read(-1 if amt is None else amt)

    def read1(self, amt: int = -1) -> bytes:
        read1 = getattr(self._buffer, "read1", None)
        if callable(read1):
            return read1(amt)
        return self._buffer.read(amt)

    def readinto(self, b: Any) -> int:
        readinto = getattr(self._buffer, "readinto", None)
        if callable(readinto):
            return readinto(b)
        data = self._buffer.read(len(b))
        b[:len(data)] = data
        return len(data)

    def readinto1(self, b: Any) -> int:
        readinto1 = getattr(self._buffer, "readinto1", None)
        if callable(readinto1):
            return readinto1(b)
        return self._buffer.readinto(b)

    def readline(self, limit: int = -1) -> bytes:
        return self._buffer.readline(limit)

    def readlines(self, hint: int = -1) -> list[bytes]:
        return self._buffer.readlines(hint)

    def peek(self, n: int = 0) -> bytes:
        pos = self._buffer.tell()
        try:
            return self._buffer.read(n)
        finally:
            self._buffer.seek(pos)

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return False

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        line = self._buffer.readline()
        if not line:
            raise StopIteration
        return line

    def close(self) -> None:
        try:
            self._buffer.close()
        finally:
            try:
                self._original.close()
            except Exception:  # noqa: BLE001
                pass

    @property
    def closed(self) -> bool:
        return self._buffer.closed

    def isclosed(self) -> bool:
        return self._buffer.closed

    def __enter__(self):
        if self._buffer.closed:
            raise ValueError("I/O operation on closed file")
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.close()
        return False

    # -- urllib response API ----------------------------------------------
    def geturl(self) -> str:
        return self.url

    def getcode(self) -> int | None:
        return self.status

    def info(self) -> Any:
        return self.headers

    def getheaders(self) -> list[tuple[str, str]]:
        return _header_items(self.headers)

    def getheader(self, name: str, default: Any = None) -> Any:
        if self.headers is None:
            return default
        try:
            return self.headers.get(name, default)
        except Exception:  # noqa: BLE001
            return default

    def __getattr__(self, name: str) -> Any:
        # 只在正常查找失败时调用；隐藏的元数据（version/length/chunked…）透传。
        original = object.__getattribute__(self, "_original")
        return getattr(original, name)

    def __repr__(self) -> str:
        return (f"<p1a_trace._BufferedResponse status={self.status!r} "
                f"url={self.url!r} closed={self.closed}>")


def _clone_http_error(exc: urllib.error.HTTPError, body: Any) -> urllib.error.HTTPError:
    """构造新的 HTTPError：保留 code/msg/headers，body 放在可重读的 BytesIO/spool。"""
    hdrs = getattr(exc, "hdrs", None)
    if hdrs is None:
        hdrs = getattr(exc, "headers", None)
    url = getattr(exc, "url", None) or getattr(exc, "filename", None) or ""
    msg = getattr(exc, "msg", None)
    if msg is None:
        msg = getattr(exc, "reason", "") or ""
    if isinstance(body, (bytes, bytearray, memoryview)):
        fp: Any = io.BytesIO(bytes(body or b""))
    else:
        fp = body
    new = urllib.error.HTTPError(url, getattr(exc, "code", None), msg, hdrs,
                                 fp)
    filename = getattr(exc, "filename", None)
    if filename:
        try:
            new.filename = filename
        except Exception:  # noqa: BLE001
            pass
    return new


# ---------------------------------------------------------------------------
# 业务状态 / 错误信息
# ---------------------------------------------------------------------------

def _error_marker_truthy(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() not in ("", "0", "false", "none", "null", "ok", "success")
    return bool(v)


def _message_from_mapping(obj: Any) -> str:
    if not isinstance(obj, Mapping):
        return ""
    err = obj.get("error")
    if isinstance(err, Mapping):
        for k in ("message", "msg", "detail", "name", "type"):
            v = err.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
            if v not in (None, ""):
                return str(v)
    elif isinstance(err, str) and err.strip():
        return err.strip()
    for k in ("message", "msg", "Msg", "errmsg", "errMsg", "ErrMsg", "errorMsg",
              "error_message", "detail", "reason", "title"):
        v = obj.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _inspect_json_business(obj: Any) -> tuple[bool, str, str]:
    """从 JSON 顶层 code/error/Success 判断业务错误。返回 (is_error, kind, message)。"""
    if not isinstance(obj, Mapping):
        return False, "", ""
    err = obj.get("error")
    if _error_marker_truthy(err):
        if isinstance(err, Mapping):
            name = str(err.get("name") or err.get("type") or "").strip()
            msg = _message_from_mapping({"error": err})
            kind = f"business_error:{name}" if name else "business_error"
            return True, kind, msg or name
        return True, "business_error", str(err)
    for key in ("Success", "success", "isSuccess", "is_success"):
        if key in obj and obj[key] is False:
            return True, "business_error", _message_from_mapping(obj)
    for key in ("code", "Code", "errcode", "errCode", "ErrCode", "error_code", "errorCode"):
        if key not in obj:
            continue
        val = obj[key]
        if val is None:
            continue
        if isinstance(val, bool):
            if val is False:
                return True, "business_error", _message_from_mapping(obj)
            continue
        s = str(val).strip()
        if not s or s in ("0", "1", "200", "ok", "OK", "success", "SUCCESS", "True", "true"):
            continue
        return True, f"business_code_{s}"[:80], _message_from_mapping(obj)
    st = obj.get("status")
    if isinstance(st, str) and st.strip().lower() in ("error", "fail", "failed", "failure"):
        return True, "business_error", _message_from_mapping(obj)
    return False, "", ""


def _exception_message(exc: BaseException) -> str:
    try:
        msg = str(exc)
    except Exception:  # noqa: BLE001
        msg = ""
    if not msg:
        reason = getattr(exc, "reason", None)
        if reason:
            msg = str(reason)
    return msg or type(exc).__name__


def _error_message_from_raw(raw: bytes, content_encoding: str) -> str:
    """从 HTTP 错误响应体里提取可读消息（JSON error.message / msg / HTML title）。"""
    decoded = _maybe_decode_gzip(raw, content_encoding)
    if decoded is None:
        decoded = raw
    if not decoded:
        return ""
    obj, ok = _try_parse_json_bytes(decoded)
    if ok:
        msg = _message_from_mapping(obj)
        if msg:
            return msg
    try:
        text = decoded.decode("utf-8", "replace").strip()
    except Exception:  # noqa: BLE001
        return ""
    if not text:
        return ""
    if text.startswith("<"):
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
        return m.group(1).strip() if m else ""
    if len(text) > 600:
        text = text[:600] + "…"
    return text


# ---------------------------------------------------------------------------
# 请求元数据（内存，不含未脱敏持久化字段）
# ---------------------------------------------------------------------------

def _prepare_meta(url: Any, args: tuple, kwargs: dict, state: "_RecorderState") -> dict[str, Any]:
    is_req = isinstance(url, urllib.request.Request)
    arg_data = kwargs.get("data") if "data" in kwargs else (args[0] if args else None)
    headers: list[tuple[str, str]] = []
    if is_req:
        full_url = url.full_url or ""
        req_data = arg_data if arg_data is not None else url.data
        try:
            method = url.get_method() or ("POST" if req_data is not None else "GET")
        except Exception:  # noqa: BLE001
            method = "POST" if req_data is not None else "GET"
        if arg_data is not None and getattr(url, "method", None) is None:
            method = "POST"
        try:
            headers = [(str(k), str(v)) for k, v in url.header_items()]
        except Exception:  # noqa: BLE001
            headers = []
    else:
        full_url = url.decode("utf-8", "replace") if isinstance(url, (bytes, bytearray)) else str(url)
        req_data = arg_data
        method = "POST" if arg_data is not None else "GET"
    method = str(method or "GET").upper()

    body_bytes = _coerce_body_bytes(req_data)
    try:
        parts = urllib.parse.urlsplit(full_url)
    except Exception:  # noqa: BLE001
        parts = urllib.parse.SplitResult("", "", full_url, "", "")

    secrets: set[str] = set(_env_secret_values())
    for hk, hv in headers:
        if _is_sensitive_key(hk):
            _add_secret_variants(hv, secrets)
        else:
            _collect_inline_secrets(hv, secrets)
    try:
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    except Exception:  # noqa: BLE001
        query_pairs = []
    for qk, qv in query_pairs:
        if _is_sensitive_key(qk):
            _add_secret_variants(qv, secrets)
        else:
            _collect_inline_secrets(qv, secrets)
    if parts.password:
        try:
            _add_secret_variants(urllib.parse.unquote(parts.password), secrets)
        except Exception:  # noqa: BLE001
            _add_secret_variants(parts.password, secrets)

    payload_obj: Any = None
    is_json = False
    if body_bytes:
        payload_obj, is_json = _try_parse_json_bytes(body_bytes)
        if is_json:
            _collect_secrets_from_obj(payload_obj, secrets)
        else:
            _collect_inline_secrets(body_bytes.decode("utf-8", "replace"), secrets)

    redacted_pairs: list[tuple[str, str]] = []
    for qk, qv in query_pairs:
        if _is_sensitive_key(qk):
            redacted_pairs.append((str(qk), REDACTED))
        else:
            redacted_pairs.append((str(qk), _redact_text(qv, secrets)))
    query_redacted = urllib.parse.urlencode(redacted_pairs)

    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    netloc = host_fmt + (f":{port}" if port is not None else "")
    path = parts.path or ""
    if parts.scheme:
        endpoint = urllib.parse.urlunsplit((parts.scheme, netloc, path, "", ""))
    else:
        endpoint = path or full_url.split("?", 1)[0].split("#", 1)[0]
    endpoint = _redact_text(endpoint, secrets)
    url_path = _redact_text(path or "/", secrets)

    if not body_bytes:
        payload_redacted: Any = None
        body_sha = _sha256_hex(b"")
    elif is_json:
        payload_redacted = _redact_obj(payload_obj, secrets)
        try:
            body_sha = _sha256_hex(_canonical_bytes(payload_redacted))
        except Exception:  # noqa: BLE001
            body_sha = _sha256_hex(repr(payload_redacted).encode("utf-8", "replace"))
    else:
        clean_bytes = _redact_bytes(body_bytes, secrets)
        body_sha = _sha256_hex(clean_bytes)
        try:
            payload_redacted = _redact_text(body_bytes.decode("utf-8"), secrets)
        except UnicodeDecodeError:
            payload_redacted = {"_binary_bytes": len(body_bytes), "_sha256": body_sha}

    canonical_query = urllib.parse.urlencode(sorted(redacted_pairs))
    fp_url = endpoint + (("?" + canonical_query) if canonical_query else "")
    fingerprint = _sha256_hex(_canonical_bytes({
        "method": method,
        "url": fp_url,
        "body_sha256": body_sha,
    }))
    attempt_index = state.next_attempt(fingerprint)

    input_key = _extract_input_key(full_url, payload_obj if is_json else None)
    input_key = _redact_text(str(input_key or ""), secrets)
    page = _extract_page(parts.query, payload_obj if is_json else None)
    request_url = _url_for_trace(full_url, secrets)

    return {
        "method": method,
        "source": infer_source(full_url),
        "input_key": input_key,
        "endpoint": endpoint,
        "url_path": url_path,
        "query_redacted": query_redacted,
        "request_payload_redacted": payload_redacted,
        "request_fingerprint_sha256": fingerprint,
        "logical_request_id": _logical_request_id(fingerprint),
        "request_url": request_url,
        "attempt_index": attempt_index,
        "page": page,
        "secrets": secrets,
    }


def _minimal_meta(url: Any, state: "_RecorderState") -> dict[str, Any]:
    """元数据提取失败时的最小记录（绝不把原始请求写进记录）。"""
    try:
        full = url.full_url if isinstance(url, urllib.request.Request) else str(url)
    except Exception:  # noqa: BLE001
        full = ""
    try:
        parts = urllib.parse.urlsplit(full)
        endpoint = f"{parts.scheme}://{parts.hostname or ''}{parts.path or ''}" if parts.scheme else ""
        source = infer_source(full)
    except Exception:  # noqa: BLE001
        endpoint = ""
        source = "unknown"
    fingerprint = _sha256_hex(_canonical_bytes({
        "method": "UNKNOWN", "url": endpoint, "body_sha256": _sha256_hex(b""),
    }))
    return {
        "method": "UNKNOWN",
        "source": source,
        "input_key": "",
        "endpoint": _redact_text(endpoint, _env_secret_values()),
        "url_path": "",
        "query_redacted": "",
        "request_payload_redacted": None,
        "request_fingerprint_sha256": fingerprint,
        "logical_request_id": _logical_request_id(fingerprint),
        "request_url": _url_for_trace(full, _env_secret_values()),
        "attempt_index": state.next_attempt(fingerprint),
        "page": None,
        "secrets": _env_secret_values(),
    }


# ---------------------------------------------------------------------------
# 记录器状态 / 落盘
# ---------------------------------------------------------------------------

class _RecorderState:
    def __init__(self, trace_dir: pathlib.Path) -> None:
        self._lock = threading.RLock()
        self.enabled = True
        self.trace_dir = pathlib.Path(trace_dir)
        self.raw_dir = self.trace_dir / RAW_DIRNAME
        self.attempts: dict[str, int] = {}

    def configure(self, trace_dir: pathlib.Path) -> None:
        new = pathlib.Path(trace_dir)
        with self._lock:
            if new != self.trace_dir:
                self.trace_dir = new
                self.raw_dir = new / RAW_DIRNAME
                self.attempts = {}
            self.enabled = True

    def next_attempt(self, fingerprint: str) -> int:
        with self._lock:
            n = int(self.attempts.get(fingerprint, 0)) + 1
            self.attempts[fingerprint] = n
            return n


def _lock_fd(fd: int) -> bool:
    """尽力而为止的 OS 文件锁（每 pid 一个文件，锁只是额外保险）。"""
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size < 1:
                return False  # Windows 上不能锁空文件的字节 0
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX)
        return True
    except Exception:  # noqa: BLE001 - 锁失败不影响同进程 thread lock + O_APPEND
        return False


def _unlock_fd(fd: int, locked: bool) -> None:
    if not locked:
        return
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001
        pass


def _append_jsonl(path: pathlib.Path, rec: Mapping[str, Any], lock: threading.RLock) -> None:
    line = json.dumps(rec, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    data = line.encode("utf-8")
    with lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                locked = _lock_fd(fd)
                try:
                    view = memoryview(data)
                    while view:
                        n = os.write(fd, view)
                        if n <= 0:
                            break
                        view = view[n:]
                finally:
                    _unlock_fd(fd, locked)
            finally:
                os.close(fd)
        except OSError as exc:
            _warn(f"append transactions failed: {type(exc).__name__}")


def _finish_transaction(
    state: _RecorderState, meta: Mapping[str, Any], *, started_at: str, ended_at: str,
    duration_ms: float, http_status: int | None, headers: Any, raw: Any,
    error_exc: BaseException | None = None,
    redirect_chain: Iterable[Mapping[str, Any]] | None = None,
    final_url: str | None = None,
) -> dict[str, Any]:
    with state._lock:
        trace_dir = state.trace_dir
        raw_dir = state.raw_dir

    secrets = meta.get("secrets") or set()
    owns_captured = not isinstance(raw, _CapturedBody)
    captured = raw if isinstance(raw, _CapturedBody) else _CapturedBody.from_bytes(raw)
    content_encoding = _ci_header(headers, "Content-Encoding").strip().lower()
    content_type = _redact_text(_ci_header(headers, "Content-Type").strip(), secrets)[:200]
    wire_sha = captured.wire_sha256
    wire_len = captured.wire_bytes

    # ---- 响应体落盘 / 哈希 -------------------------------------------------
    # 小响应走 v464 原有路径（整体脱敏 + JSON 业务状态解析）；大响应按块扫描，
    # 无脱敏触发时把 spool 直接复制成 raw 文件，不整体载入内存。
    decoded: bytes | None = None
    stored_bytes: bytes | None = None
    stored_from_capture = False
    was_redacted = False
    stored_sha = wire_sha
    stored_len = wire_len
    decoded_sha = ""
    decoded_len: int | None = None
    raw_for_message: bytes | None = None
    inspect_body = True
    inspection_skipped = False

    gz_ok = False
    gz_sha = ""
    gz_len: int | None = None
    gz_needs_redaction = False
    if wire_len > 0 and _is_gzip_candidate(captured, content_encoding):
        gz_ok, gz_sha, gz_len, gz_needs_redaction = _scan_gzip_stream(captured, secrets)
    raw_large = wire_len > _INSPECT_BODY_LIMIT
    decoded_large = bool(gz_ok and gz_len is not None and gz_len > _INSPECT_BODY_LIMIT)
    heavy = raw_large or decoded_large

    if heavy:
        inspect_body = False
        inspection_skipped = True
        raw_needs_redaction = _scan_stream_for_redaction(captured.spool, secrets) if wire_len else False
        if raw_needs_redaction or gz_needs_redaction:
            raw_bytes = captured.materialize()
            stored_raw, decoded, was_redacted = _sanitize_raw(raw_bytes, content_encoding, secrets)
            stored_bytes = stored_raw
            stored_sha = _sha256_hex(stored_raw)
            stored_len = len(stored_raw)
            decoded_sha = _sha256_hex(decoded) if decoded is not None else ""
            decoded_len = len(decoded) if decoded is not None else None
            raw_for_message = raw_bytes
        else:
            stored_from_capture = True
            stored_sha = wire_sha
            stored_len = wire_len
            was_redacted = False
            if gz_ok:
                decoded_sha = gz_sha
                decoded_len = gz_len
            else:
                decoded_sha = ""
                decoded_len = None
            raw_for_message = None
    else:
        raw_bytes = captured.materialize() if wire_len else b""
        stored_raw, decoded, was_redacted = _sanitize_raw(raw_bytes, content_encoding, secrets)
        stored_bytes = stored_raw
        stored_sha = _sha256_hex(stored_raw)
        stored_len = len(stored_raw)
        decoded_sha = _sha256_hex(decoded) if decoded is not None else ""
        decoded_len = len(decoded) if decoded is not None else None
        raw_for_message = raw_bytes

    error_type = ""
    error_message = ""
    if isinstance(error_exc, urllib.error.HTTPError):
        try:
            http_status = int(error_exc.code)
        except Exception:  # noqa: BLE001
            pass
        business_status = f"http_{http_status}" if http_status is not None else "error"
        error_type = type(error_exc).__name__
        if raw_for_message is not None:
            error_message = _error_message_from_raw(raw_for_message, content_encoding)
        error_message = error_message or _exception_message(error_exc)
    elif error_exc is not None:
        if isinstance(error_exc, (urllib.error.URLError, TimeoutError, ConnectionError,
                                  OSError, http.client.HTTPException)):
            business_status = "network_error"
        else:
            business_status = "error"
        error_type = type(error_exc).__name__
        error_message = _exception_message(error_exc)
    else:
        business_status = "ok"
        if isinstance(http_status, int) and http_status >= 400:
            business_status = f"http_{http_status}"
            error_type = "HTTPStatusError"
            error_message = f"HTTP {http_status}"
        elif inspect_body and raw_for_message is not None:
            decoded_for_json = decoded if decoded is not None else raw_for_message
            obj, ok = _try_parse_json_bytes(decoded_for_json)
            if ok:
                is_err, kind, msg = _inspect_json_business(obj)
                if is_err:
                    business_status = "error"
                    error_type = kind or "business_error"
                    error_message = msg or _message_from_mapping(obj) or kind
    error_type = (error_type or "")[:160]
    error_message = _clean_message(_redact_text(error_message, secrets)) if error_message else ""

    txn_id = str(uuid.uuid4())
    raw_rel = ""
    tmp_path: pathlib.Path | None = None
    try:
        raw_dir.mkdir(parents=True, exist_ok=True)
        target = raw_dir / f"{txn_id}.bin"
        tmp_path = raw_dir / f".{txn_id}.bin.tmp"
        if stored_from_capture:
            stored_sha, stored_len = _copy_stream_to_path(captured.spool, tmp_path)
        else:
            tmp_path.write_bytes(stored_bytes if stored_bytes is not None else b"")
        os.replace(tmp_path, target)
        raw_rel = f"{RAW_DIRNAME}/{txn_id}.bin"
    except Exception as exc:  # noqa: BLE001
        _warn(f"raw write failed: {type(exc).__name__}")
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except Exception:  # noqa: BLE001
                pass

    attempt = int(meta.get("attempt_index") or 1)
    fingerprint = str(meta.get("request_fingerprint_sha256") or "")
    chain: list[dict[str, Any]] = []
    for hop in redirect_chain or ():
        if isinstance(hop, Mapping):
            chain.append(dict(hop))
    if final_url is None:
        final_url = str(meta.get("request_url") or meta.get("endpoint") or "")
    rec: dict[str, Any] = {
        "txn_id": txn_id,
        "ts_utc": started_at,
        "process_id": os.getpid(),
        "thread_id": threading.get_ident(),
        "attempt_index": attempt,
        "is_retry": attempt > 1,
        "source": meta.get("source") or "unknown",
        "input_key": meta.get("input_key") or "",
        "method": meta.get("method") or "GET",
        "endpoint": meta.get("endpoint") or "",
        "url_path": meta.get("url_path") or "/",
        "query_redacted": meta.get("query_redacted") or "",
        "request_payload_redacted": meta.get("request_payload_redacted"),
        "request_fingerprint_sha256": fingerprint,
        "logical_request_id": str(meta.get("logical_request_id") or _logical_request_id(fingerprint)),
        "started_at": started_at,
        "ended_at": ended_at,
        "duration_ms": round(float(duration_ms), 3),
        "http_status": http_status,
        "business_status": business_status,
        "error_type": error_type,
        "error_message_redacted": error_message,
        "response_content_encoding": content_encoding,
        "response_content_type": content_type,
        "raw_response_sha256": wire_sha,
        "raw_response_bytes": wire_len,
        "raw_stored_sha256": stored_sha,
        "raw_stored_bytes": stored_len,
        "raw_redacted": bool(was_redacted),
        "raw_path": raw_rel,
        "raw_decoded_sha256": decoded_sha,
        "decoded_response_bytes": decoded_len,
        "rate_limit_headers": _rate_limit_headers(headers, secrets),
        "page": meta.get("page"),
        "parser_version": PARSER_VERSION,
        "unit_currency": "",
        "final_url": str(final_url or ""),
        "redirect_chain": chain,
        "redirect_count": len(chain),
        "business_inspection": "skipped_large_body" if inspection_skipped else "full",
    }
    _append_jsonl(trace_dir / f"transactions-{os.getpid()}.jsonl", rec, state._lock)
    if owns_captured:
        captured.close()
    return rec


def _partial_bytes(exc: BaseException) -> bytes:
    partial = getattr(exc, "partial", None)
    if isinstance(partial, (bytes, bytearray, memoryview)):
        return bytes(partial)
    return b""


def _make_wrapper(original: Any, state: _RecorderState):
    def _p1a_trace_urlopen(url, *args, **kwargs):
        if not state.enabled:
            return original(url, *args, **kwargs)
        try:
            meta = _prepare_meta(url, args, kwargs, state)
        except Exception as exc:  # noqa: BLE001 - 记录器失败不改调用者行为
            _warn(f"request metadata failed: {type(exc).__name__}")
            try:
                meta = _minimal_meta(url, state)
            except Exception:  # noqa: BLE001
                meta = {
                    "method": "UNKNOWN", "source": "unknown", "input_key": "",
                    "endpoint": "", "url_path": "", "query_redacted": "",
                    "request_payload_redacted": None,
                    "request_fingerprint_sha256": "", "attempt_index": 1,
                    "logical_request_id": "", "request_url": "",
                    "page": None, "secrets": set(),
                }
        if not meta.get("request_url"):
            try:
                raw_url = url.full_url if isinstance(url, urllib.request.Request) else url
                meta["request_url"] = _url_for_trace(raw_url, meta.get("secrets") or ())
            except Exception:  # noqa: BLE001
                pass
        started_at = _utc_now()
        started_mono = time.perf_counter()

        # context=/cafile=... 时 urlopen 会临时 build_opener，观察器挂不上去；
        # 这类调用仍记 final_url，只是 redirect_chain 为空。
        try:
            if not any(kwargs.get(name) for name in ("context", "cafile", "capath", "cadefault")):
                _ensure_redirect_observer_installed()
        except Exception as exc:  # noqa: BLE001
            _warn(f"redirect observer install failed: {type(exc).__name__}")
        ctx = _begin_request_trace(meta)

        try:
            try:
                resp = original(url, *args, **kwargs)
            except urllib.error.HTTPError as exc:
                snapshot = _end_request_trace(ctx)
                ctx = None
                ended_at = _utc_now()
                duration_ms = (time.perf_counter() - started_mono) * 1000.0
                captured, _read_exc = _capture_stream(exc)
                try:
                    exc.close()
                except Exception:  # noqa: BLE001
                    pass
                secrets = meta.get("secrets") or set()
                final_url = _final_url_from_exception(exc, snapshot, secrets)
                try:
                    _finish_transaction(
                        state, meta, started_at=started_at, ended_at=ended_at,
                        duration_ms=duration_ms, http_status=getattr(exc, "code", None),
                        headers=getattr(exc, "headers", None) or getattr(exc, "hdrs", None),
                        raw=captured, error_exc=exc,
                        redirect_chain=snapshot.get("redirect_chain"),
                        final_url=final_url)
                except Exception as rec_exc:  # noqa: BLE001
                    _warn(f"record HTTPError failed: {type(rec_exc).__name__}")
                try:
                    captured.rewind()
                    new_exc = _clone_http_error(exc, captured.spool)
                except Exception as clone_exc:  # noqa: BLE001
                    _warn(f"clone HTTPError failed: {type(clone_exc).__name__}")
                    captured.close()
                    raise
                raise new_exc from None
            except Exception as exc:  # noqa: BLE001 - 网络/超时等：记录后原样抛出
                snapshot = _end_request_trace(ctx)
                ctx = None
                ended_at = _utc_now()
                duration_ms = (time.perf_counter() - started_mono) * 1000.0
                final_url = _final_url_from_exception(exc, snapshot, meta.get("secrets") or set())
                try:
                    _finish_transaction(
                        state, meta, started_at=started_at, ended_at=ended_at,
                        duration_ms=duration_ms, http_status=None, headers=None,
                        raw=b"", error_exc=exc,
                        redirect_chain=snapshot.get("redirect_chain"),
                        final_url=final_url)
                except Exception as rec_exc:  # noqa: BLE001
                    _warn(f"record exception failed: {type(rec_exc).__name__}")
                raise
            snapshot = _end_request_trace(ctx)
            ctx = None
        finally:
            if ctx is not None:
                _end_request_trace(ctx)

        # 成功返回：按块读入 spool（大响应自动落盘），同时增量算 wire sha256。
        captured, read_exc = _capture_stream(resp)
        ended_at = _utc_now()
        duration_ms = (time.perf_counter() - started_mono) * 1000.0
        status = _response_status(resp)
        headers = getattr(resp, "headers", None)
        if headers is None:
            try:
                headers = resp.info()
            except Exception:  # noqa: BLE001
                headers = None
        secrets = meta.get("secrets") or set()
        try:
            final_raw = resp.geturl()
        except Exception:  # noqa: BLE001
            try:
                final_raw = getattr(resp, "url", "") or ""
            except Exception:  # noqa: BLE001
                final_raw = ""
        if final_raw:
            final_url = _url_for_trace(final_raw, secrets)
        else:
            final_url = str(snapshot.get("current_url") or "")
        try:
            _finish_transaction(
                state, meta, started_at=started_at, ended_at=ended_at,
                duration_ms=duration_ms, http_status=status, headers=headers,
                raw=captured, error_exc=read_exc,
                redirect_chain=snapshot.get("redirect_chain"),
                final_url=final_url)
        except Exception as rec_exc:  # noqa: BLE001
            _warn(f"record response failed: {type(rec_exc).__name__}")
        if read_exc is not None:
            captured.close()
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
            raise read_exc
        try:
            captured.rewind()
            return _BufferedResponse(resp, captured.spool)
        except Exception:  # noqa: BLE001 - 极端情况退回原响应，不破坏调用者
            captured.close()
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
            raise

    _p1a_trace_urlopen._iia_p1a_trace_wrapper = True  # type: ignore[attr-defined]
    _p1a_trace_urlopen._iia_p1a_original = original  # type: ignore[attr-defined]
    _p1a_trace_urlopen._iia_p1a_state = state  # type: ignore[attr-defined]
    try:
        _p1a_trace_urlopen.__name__ = getattr(original, "__name__", "urlopen")
        _p1a_trace_urlopen.__doc__ = getattr(original, "__doc__", None)
        _p1a_trace_urlopen.__wrapped__ = original  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    return _p1a_trace_urlopen


# ---------------------------------------------------------------------------
# 安装 / 卸载
# ---------------------------------------------------------------------------

def install_from_env() -> bool:
    """按 ``IIA_P1A_TRACE_DIR`` 安装记录器（幂等、线程安全）。

    * env 非空：把 ``urllib.request.urlopen`` 包成记录器；若已经是记录器则复用
      并更新目录（同目录不重置 attempt 计数）。返回 True。
    * env 为空：若当前是我们的包装则恢复原 ``urlopen``，返回 False。
    """
    raw_dir = os.environ.get(TRACE_ENV, "")
    trace_dir = raw_dir.strip() if isinstance(raw_dir, str) else ""
    with _INSTALL_LOCK:
        current = urllib.request.urlopen
        if not trace_dir:
            if getattr(current, "_iia_p1a_trace_wrapper", False) is True:
                original = getattr(current, "_iia_p1a_original", None)
                state = getattr(current, "_iia_p1a_state", None)
                if state is not None:
                    state.enabled = False
                if original is not None:
                    urllib.request.urlopen = original
            return False
        path = pathlib.Path(trace_dir).expanduser()
        try:
            path = path.resolve()
        except Exception:  # noqa: BLE001
            pass
        if getattr(current, "_iia_p1a_trace_wrapper", False) is True:
            state = getattr(current, "_iia_p1a_state", None)
            if state is not None and hasattr(state, "configure"):
                state.configure(path)
                try:
                    state.trace_dir.mkdir(parents=True, exist_ok=True)
                    state.raw_dir.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    _warn(f"trace dir not writable: {type(exc).__name__}")
                return True
            # 不是本模块装的“假包装”，保守回退到重新包装，避免漏记。
        state = _RecorderState(path)
        try:
            state.trace_dir.mkdir(parents=True, exist_ok=True)
            state.raw_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            _warn(f"trace dir not writable: {type(exc).__name__}")
        wrapper = _make_wrapper(current, state)
        urllib.request.urlopen = wrapper
        try:
            _ensure_redirect_observer_installed()
        except Exception as exc:  # noqa: BLE001
            _warn(f"redirect observer install failed: {type(exc).__name__}")
        return True


def uninstall() -> bool:
    """恢复安装前的 ``urllib.request.urlopen``；返回是否确实卸载了包装。"""
    with _INSTALL_LOCK:
        current = urllib.request.urlopen
        if getattr(current, "_iia_p1a_trace_wrapper", False) is not True:
            return False
        state = getattr(current, "_iia_p1a_state", None)
        if state is not None:
            state.enabled = False
        original = getattr(current, "_iia_p1a_original", None)
        if original is not None:
            urllib.request.urlopen = original
        return True


def is_installed() -> bool:
    return getattr(urllib.request.urlopen, "_iia_p1a_trace_wrapper", False) is True


# ---------------------------------------------------------------------------
# finalize / verify
# ---------------------------------------------------------------------------

def _transaction_files(trace_dir: pathlib.Path) -> list[pathlib.Path]:
    try:
        return sorted(p for p in trace_dir.glob("transactions-*.jsonl") if p.is_file())
    except OSError:
        return []


def _read_transaction_logs(trace_dir: pathlib.Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """读所有 transactions-*.jsonl。返回 (records, malformed, files)。"""
    records: list[dict[str, Any]] = []
    malformed: list[dict[str, Any]] = []
    files = _transaction_files(trace_dir)
    for path in files:
        try:
            with open(path, "r", encoding="utf-8", errors="strict") as fh:
                for lineno, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except Exception:  # noqa: BLE001
                        malformed.append({"file": path.name, "line": lineno})
                        continue
                    if isinstance(rec, dict):
                        records.append(rec)
                    else:
                        malformed.append({"file": path.name, "line": lineno})
        except OSError:
            malformed.append({"file": path.name, "line": 0})
    return records, malformed, [p.name for p in files]


def _transaction_sort_key(rec: Mapping[str, Any]) -> tuple[str, int, str]:
    try:
        pid = int(rec.get("process_id") or 0)
    except Exception:  # noqa: BLE001
        pid = 0
    return (str(rec.get("started_at") or ""), pid, str(rec.get("txn_id") or ""))


def _canonical_hash(records: list[dict[str, Any]]) -> str:
    return _sha256_hex(_canonical_bytes(records))


def _raw_file_missing(trace_dir: pathlib.Path, rec: Mapping[str, Any]) -> bool:
    rel = rec.get("raw_path")
    if not isinstance(rel, str) or not rel.strip():
        return True
    try:
        return not (trace_dir / rel).is_file()
    except Exception:  # noqa: BLE001
        return True


def _is_failed(rec: Mapping[str, Any]) -> bool:
    return str(rec.get("business_status") or "") != "ok"


def finalize_trace(trace_dir: str | os.PathLike, out_path: str | os.PathLike | None = None) -> dict[str, Any]:
    """合并所有 ``transactions-*.jsonl``（按 started_at 排序）并写索引。

    默认写 ``<trace_dir>/p1a_transactions.json``；返回写出的索引 dict。
    索引含全量事务记录（``transactions``，均为摘要元数据，不含响应体 base64）、
    ``canonical_hash`` = sha256(canonical JSON of transactions)、总数 / 失败数 /
    source 计数 / http/business 状态计数 / 缺 raw 文件数。
    """
    tdir = pathlib.Path(trace_dir)
    records, malformed, files = _read_transaction_logs(tdir)
    records.sort(key=_transaction_sort_key)
    total = len(records)
    failed = sum(1 for r in records if _is_failed(r))
    by_source: dict[str, int] = {}
    by_business: dict[str, int] = {}
    by_http: dict[str, int] = {}
    missing_raw: list[str] = []
    for rec in records:
        src = str(rec.get("source") or "unknown")
        by_source[src] = by_source.get(src, 0) + 1
        bs = str(rec.get("business_status") or "")
        by_business[bs] = by_business.get(bs, 0) + 1
        hs = rec.get("http_status")
        hkey = "null" if hs is None else str(hs)
        by_http[hkey] = by_http.get(hkey, 0) + 1
        if _raw_file_missing(tdir, rec):
            missing_raw.append(str(rec.get("txn_id") or ""))
    canon = _canonical_hash(records)
    index: dict[str, Any] = {
        "schema": INDEX_SCHEMA,
        "parser_version": PARSER_VERSION,
        "generated_at": _utc_now(),
        "hash_algorithm": "sha256",
        "canonicalization": (
            "canonical-json/1: sha256(json.dumps(transactions, ensure_ascii=False, "
            "sort_keys=True, separators=(',', ':')).encode('utf-8')); transactions "
            "sorted by (started_at, process_id, txn_id)"
        ),
        "transaction_files": files,
        "total": total,
        "transaction_count": total,
        "failed": failed,
        "failed_count": failed,
        "ok_count": total - failed,
        "by_source": dict(sorted(by_source.items())),
        "source_counts": dict(sorted(by_source.items())),
        "by_business_status": dict(sorted(by_business.items())),
        "by_http_status": dict(sorted(by_http.items())),
        "missing_raw_count": len(missing_raw),
        "missing_raw": missing_raw,
        "malformed_line_count": len(malformed),
        "malformed_lines": malformed,
        "canonical_hash": canon,
        "canonical_sha256": canon,
        "transactions": records,
    }
    out = pathlib.Path(out_path) if out_path is not None else (tdir / "p1a_transactions.json")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(f".{out.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, out)
    except OSError as exc:
        _warn(f"write index failed: {type(exc).__name__}")
        raise
    return index


class TraceVerification(dict):
    """verify_trace 的返回类型：仍是 dict，bool(result) == result["ok"]。"""

    def __bool__(self) -> bool:  # pragma: no cover - trivial
        return bool(self.get("ok"))


def _known_secrets_verify(extra: Iterable[str] | None = None) -> set[str]:
    out: set[str] = set()
    for s in _env_secret_values():
        if len(s) >= 4:
            out.add(s)
    # 可选：运行时 token（若 config 可用且能读到）。失败完全忽略。
    try:
        import config as _config  # type: ignore
        try:
            tok = _config.read_token()
        except Exception:  # noqa: BLE001
            tok = ""
        if isinstance(tok, str) and len(tok) >= 4:
            out.add(tok)
    except Exception:  # noqa: BLE001
        pass
    for s in extra or ():
        if isinstance(s, str) and len(s) >= 4:
            out.add(s)
    return out


def _iter_payload_sensitive_keys(value: Any, path: str = "") -> Iterable[str]:
    if isinstance(value, Mapping):
        for k, v in value.items():
            sub = f"{path}.{k}" if path else str(k)
            if _is_sensitive_key(k):
                yield sub
            else:
                yield from _iter_payload_sensitive_keys(v, sub)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _iter_payload_sensitive_keys(v, f"{path}[{i}]")


def _text_has_secret(text: str, secrets: Iterable[str]) -> bool:
    for sec in _sorted_secrets(secrets):
        if sec in text:
            return True
    return False


def _find_text_leak_rules(text: str, secrets: Iterable[str]) -> list[str]:
    rules: list[str] = []
    if _text_has_secret(text, secrets):
        rules.append("known_secret")
    if _AUTH_INLINE_RE.search(text):
        rules.append("authorization_header")
    for m in _BEARER_RE.finditer(text):
        if m.group(2) and not m.group(2).upper().startswith("REDACT"):
            rules.append("bearer_token")
            break
    for m in _SENSITIVE_JSON_RE.finditer(text):
        val = m.group(2).strip()
        if val and not re.fullmatch(r"(?i)(?:REDACTED|\*+|\[REDACTED\]|<redacted>)", val):
            rules.append("sensitive_json_field")
            break
    for m in _QUERY_SECRET_RE.finditer(text):
        val = m.group(2).strip()
        if val and not re.fullmatch(r"(?i)(?:REDACTED|\*+|\[REDACTED\]|<redacted>)", val):
            rules.append("sensitive_query_value")
            break
    # 去重保持顺序
    out: list[str] = []
    for r in rules:
        if r not in out:
            out.append(r)
    return out


def _check_safe_raw_rel(rel: Any) -> tuple[bool, str]:
    if not isinstance(rel, str) or not rel.strip():
        return False, ""
    s = rel.replace("\\", "/")
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return False, s
    parts = pathlib.PurePosixPath(s).parts
    if any(p in ("..", "") for p in parts) or not parts:
        return False, s
    return True, s


def verify_trace(trace_dir: str | os.PathLike, index_path: Any = None, *,
                 secrets: Iterable[str] | None = None) -> TraceVerification:
    """校验 trace 完整性：raw 文件存在、sha256、canonical hash、无 token 泄漏。

    ``index_path`` 可以是 ``p1a_transactions.json`` 的路径，也可以是 finalize
    返回的 index dict（或 None → ``<trace_dir>/p1a_transactions.json``）。
    返回 dict：``ok``、``errors``、``missing_raw``、``hash_mismatches``、
    ``token_leaks`` 等；结果为假时 ``bool(result)`` 为 False。
    """
    tdir = pathlib.Path(trace_dir)
    errors: list[str] = []
    warnings: list[str] = []
    missing_raw: list[str] = []
    hash_mismatches: list[dict[str, Any]] = []
    token_leaks: list[dict[str, Any]] = []
    summary_mismatches: list[str] = []
    index: dict[str, Any] | None = None
    index_label = ""
    if isinstance(index_path, Mapping):
        index = dict(index_path)
        index_label = "<index-dict>"
    else:
        ipath = pathlib.Path(index_path) if index_path is not None else (tdir / "p1a_transactions.json")
        index_label = str(ipath)
        try:
            loaded = json.loads(ipath.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                index = loaded
            else:
                errors.append("index_not_object")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"index_unreadable:{type(exc).__name__}")

    known = _known_secrets_verify(secrets)
    result: TraceVerification = TraceVerification({
        "schema": VERIFY_SCHEMA,
        "ok": False,
        "verified_at": _utc_now(),
        "trace_dir": str(tdir),
        "index_source": index_label,
        "errors": errors,
        "warnings": warnings,
        "missing_raw": missing_raw,
        "hash_mismatches": hash_mismatches,
        "token_leaks": token_leaks,
        "summary_mismatches": summary_mismatches,
        "checked_transactions": 0,
        "raw_files_checked": 0,
        "redacted_raw_files": 0,
        "canonical_hash_ok": False,
        "expected_canonical_hash": "",
        "computed_canonical_hash": "",
        "logs_merged_hash": "",
    })
    if index is None:
        return result

    records = index.get("transactions")
    if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
        errors.append("transactions_missing_or_invalid")
        return result
    result["checked_transactions"] = len(records)

    # 1) canonical hash（对 index 里的 transactions 重新规范化计算）
    expected = index.get("canonical_hash") or index.get("canonical_sha256") or ""
    if not isinstance(expected, str) or not expected:
        errors.append("canonical_hash_missing")
    if "canonical_hash" in index and "canonical_sha256" in index:
        if index.get("canonical_hash") != index.get("canonical_sha256"):
            errors.append("canonical_hash_alias_mismatch")
    try:
        computed = _canonical_hash(records)
    except Exception as exc:  # noqa: BLE001
        computed = ""
        errors.append(f"canonical_hash_uncomputable:{type(exc).__name__}")
    result["expected_canonical_hash"] = expected if isinstance(expected, str) else ""
    result["computed_canonical_hash"] = computed
    canonical_ok = bool(expected) and computed == expected
    if expected and computed and not canonical_ok:
        errors.append("canonical_hash_mismatch")
    result["canonical_hash_ok"] = canonical_ok

    # 1b) 若还有 transaction logs，重新合并后应与 index 的 canonical hash 一致
    log_records, malformed, log_files = _read_transaction_logs(tdir)
    log_records.sort(key=_transaction_sort_key)
    if log_files:
        log_hash = _canonical_hash(log_records)
        result["logs_merged_hash"] = log_hash
        if log_hash != expected:
            errors.append("canonical_hash_mismatch_vs_transaction_logs")
        if malformed:
            warnings.append(f"malformed_transaction_lines:{len(malformed)}")
    else:
        warnings.append("no_transaction_logs_to_cross_check")
    if malformed and not log_files:
        warnings.append(f"malformed_transaction_lines:{len(malformed)}")

    # 2) 汇总计数一致性
    def _cmp(name: str, want: Any) -> None:
        if name in index and index.get(name) != want:
            summary_mismatches.append(f"{name}:index={index.get(name)!r},computed={want!r}")
            errors.append(f"summary_mismatch:{name}")

    total = len(records)
    failed = sum(1 for r in records if _is_failed(r))
    by_source: dict[str, int] = {}
    missing_ids: list[str] = []
    for r in records:
        src = str(r.get("source") or "unknown")
        by_source[src] = by_source.get(src, 0) + 1
        if _raw_file_missing(tdir, r):
            missing_ids.append(str(r.get("txn_id") or ""))
    _cmp("total", total)
    _cmp("transaction_count", total)
    _cmp("failed", failed)
    _cmp("failed_count", failed)
    _cmp("ok_count", total - failed)
    _cmp("by_source", dict(sorted(by_source.items())))
    _cmp("source_counts", dict(sorted(by_source.items())))
    _cmp("missing_raw_count", len(missing_ids))

    # 3) 逐事务：必备字段、txn 唯一、raw 存在、哈希、decoded hash
    seen_txn: set[str] = set()
    raw_checked = 0
    redacted_raw = 0
    for i, rec in enumerate(records):
        txn = str(rec.get("txn_id") or "")
        label = txn or f"#{i}"
        for field in TRANSACTION_FIELDS:
            if field not in rec:
                errors.append(f"missing_field:{label}:{field}")
        if txn:
            if txn in seen_txn:
                errors.append(f"duplicate_txn_id:{txn}")
            seen_txn.add(txn)
        if rec.get("parser_version") not in (None, PARSER_VERSION):
            warnings.append(f"parser_version_differs:{label}:{rec.get('parser_version')}")
        rel = rec.get("raw_path")
        ok_rel, rel_norm = _check_safe_raw_rel(rel)
        if not ok_rel:
            missing_raw.append(txn or label)
            if rel:
                errors.append(f"unsafe_raw_path:{label}")
            continue
        target = tdir / rel_norm
        try:
            resolved = target.resolve(strict=False)
            base_resolved = tdir.resolve(strict=False)
            if hasattr(resolved, "is_relative_to"):
                inside = resolved.is_relative_to(base_resolved)
            else:  # pragma: no cover - Python<3.9
                inside = str(resolved).startswith(str(base_resolved) + os.sep)
        except Exception:  # noqa: BLE001
            inside = False
        if not inside:
            missing_raw.append(txn or label)
            errors.append(f"unsafe_raw_path:{label}")
            continue
        if not target.is_file():
            missing_raw.append(txn or label)
            continue
        raw_checked += 1
        try:
            stored = target.read_bytes()
        except OSError:
            missing_raw.append(txn or label)
            continue
        stored_sha = _sha256_hex(stored)
        wire_sha = rec.get("raw_response_sha256")
        rec_stored_sha = rec.get("raw_stored_sha256")
        was_redacted = bool(rec.get("raw_redacted"))
        if was_redacted:
            redacted_raw += 1
        if rec_stored_sha:
            if stored_sha != rec_stored_sha:
                hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                        "field": "raw_stored_sha256",
                                        "expected": rec_stored_sha, "actual": stored_sha})
        elif not was_redacted and stored_sha != wire_sha:
            hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                    "field": "raw_response_sha256",
                                    "expected": wire_sha, "actual": stored_sha})
        if not was_redacted:
            if stored_sha != wire_sha:
                if not any(m.get("txn_id") == txn and m.get("field") == "raw_stored_sha256"
                           for m in hash_mismatches):
                    hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                            "field": "raw_response_sha256",
                                            "expected": wire_sha, "actual": stored_sha})
            if rec.get("raw_response_bytes") != len(stored):
                hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                        "field": "raw_response_bytes",
                                        "expected": rec.get("raw_response_bytes"),
                                        "actual": len(stored)})
        else:
            if rec.get("raw_stored_bytes") is not None and rec.get("raw_stored_bytes") != len(stored):
                hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                        "field": "raw_stored_bytes",
                                        "expected": rec.get("raw_stored_bytes"),
                                        "actual": len(stored)})
            if rec.get("raw_response_sha256") and rec_stored_sha and rec_stored_sha == wire_sha:
                warnings.append(f"raw_redacted_but_hashes_equal:{label}")
        decoded_sha = rec.get("raw_decoded_sha256") or ""
        if decoded_sha:
            decoded = _maybe_decode_gzip(stored, rec.get("response_content_encoding") or "")
            if decoded is None:
                hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                        "field": "raw_decoded_sha256",
                                        "expected": decoded_sha, "actual": None})
            else:
                actual_dec = _sha256_hex(decoded)
                if actual_dec != decoded_sha:
                    hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                            "field": "raw_decoded_sha256",
                                            "expected": decoded_sha, "actual": actual_dec})
                if rec.get("decoded_response_bytes") not in (None, len(decoded)):
                    hash_mismatches.append({"txn_id": txn, "raw_path": rel_norm,
                                            "field": "decoded_response_bytes",
                                            "expected": rec.get("decoded_response_bytes"),
                                            "actual": len(decoded)})
        # 4) 逐事务结构化泄漏检查
        for sub in _iter_payload_sensitive_keys(rec.get("request_payload_redacted")):
            token_leaks.append({"where": f"txn:{label}:request_payload_redacted",
                                "rule": "payload_sensitive_key", "path": sub})
            errors.append(f"token_leak:{label}:request_payload_redacted:{sub}")
        q = rec.get("query_redacted")
        if isinstance(q, str) and q:
            try:
                qpairs = urllib.parse.parse_qsl(q, keep_blank_values=True)
            except Exception:  # noqa: BLE001
                qpairs = []
            for qk, qv in qpairs:
                if _is_sensitive_key(qk) and qv and qv not in (
                        REDACTED, "***", "[REDACTED]", "<redacted>"):
                    token_leaks.append({"where": f"txn:{label}:query_redacted",
                                        "rule": "query_sensitive_value"})
                    errors.append(f"token_leak:{label}:query_redacted:{qk}")
        for field in ("error_message_redacted", "endpoint", "url_path", "input_key",
                      "response_content_type", "final_url"):
            val = rec.get(field)
            if isinstance(val, str) and val:
                for rule in _find_text_leak_rules(val, known):
                    token_leaks.append({"where": f"txn:{label}:{field}", "rule": rule})
                    errors.append(f"token_leak:{label}:{field}:{rule}")
        chain = rec.get("redirect_chain")
        if isinstance(chain, list):
            for hi, hop in enumerate(chain):
                if not isinstance(hop, Mapping):
                    continue
                for hfield in ("url", "location", "next_url"):
                    hval = hop.get(hfield)
                    if isinstance(hval, str) and hval:
                        for rule in _find_text_leak_rules(hval, known):
                            token_leaks.append({
                                "where": f"txn:{label}:redirect_chain[{hi}].{hfield}",
                                "rule": rule,
                            })
                            errors.append(
                                f"token_leak:{label}:redirect_chain[{hi}].{hfield}:{rule}")
        if isinstance(rec.get("rate_limit_headers"), Mapping):
            for k, v in rec["rate_limit_headers"].items():
                for rule in _find_text_leak_rules(str(v), known):
                    token_leaks.append({"where": f"txn:{label}:rate_limit_headers.{k}", "rule": rule})
                    errors.append(f"token_leak:{label}:rate_limit_headers:{k}:{rule}")
        # raw 文件泄漏扫描（含 gzip 解压后）
        probe = stored
        candidates = [probe]
        decoded_for_scan = _maybe_decode_gzip(stored, rec.get("response_content_encoding") or "")
        if decoded_for_scan is not None:
            candidates.append(decoded_for_scan)
        raw_rules: list[str] = []
        for blob in candidates:
            try:
                for sec in _sorted_secrets(known):
                    if sec.encode("utf-8", "ignore") in blob:
                        if "known_secret" not in raw_rules:
                            raw_rules.append("known_secret")
                text = blob.decode("latin-1")
                for rule in _find_text_leak_rules(text, ()):
                    if rule not in raw_rules:
                        raw_rules.append(rule)
            except Exception:  # noqa: BLE001
                pass
        if raw_rules:
            token_leaks.append({"where": f"raw:{rel_norm}", "rule": ",".join(raw_rules)})
            errors.append(f"token_leak:raw:{rel_norm}:{','.join(raw_rules)}")

    result["raw_files_checked"] = raw_checked
    result["redacted_raw_files"] = redacted_raw
    missing_raw.extend(missing_ids)
    missing_raw = list(dict.fromkeys(x for x in missing_raw if x is not None))
    result["missing_raw"] = missing_raw
    if missing_raw:
        errors.append(f"missing_raw_files:{len(missing_raw)}")
    if hash_mismatches:
        errors.append(f"hash_mismatches:{len(hash_mismatches)}")

    # 5) index 文本与 transaction logs 文本的泄漏扫描（已知秘密 / Authorization /
    #    Bearer / 敏感 JSON 键值 / query 敏感值）
    try:
        plain_index = json.dumps(index, ensure_ascii=False, sort_keys=True)
    except Exception:  # noqa: BLE001
        plain_index = ""
    rules = _find_text_leak_rules(plain_index, known)
    if rules:
        token_leaks.append({"where": "index", "rule": ",".join(rules)})
        errors.append(f"token_leak:index:{','.join(rules)}")
    if index_label != "<index-dict>":
        try:
            idx_text = pathlib.Path(index_label).read_text(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            idx_text = ""
        file_rules = _find_text_leak_rules(idx_text, known)
        if file_rules:
            token_leaks.append({"where": "index-file", "rule": ",".join(file_rules)})
            errors.append(f"token_leak:index-file:{','.join(file_rules)}")
    for lf in log_files:
        try:
            ltext = (tdir / lf).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        log_rules = _find_text_leak_rules(ltext, known)
        if log_rules:
            token_leaks.append({"where": lf, "rule": ",".join(log_rules)})
            errors.append(f"token_leak:{lf}:{','.join(log_rules)}")

    # 去重错误文本（保留顺序）
    deduped: list[str] = []
    for e in errors:
        if e not in deduped:
            deduped.append(e)
    result["errors"] = deduped
    result["ok"] = not deduped
    result["summary"] = {
        "total": total,
        "failed": failed,
        "by_source": dict(sorted(by_source.items())),
        "missing_raw": len(missing_raw),
        "raw_files_checked": raw_checked,
        "redacted_raw_files": redacted_raw,
        "token_leaks": len(token_leaks),
    }
    return result
