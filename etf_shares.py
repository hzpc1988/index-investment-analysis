# -*- coding: utf-8 -*-
"""沪深交易所正式披露的 ETF 日度总份额（官方来源，不是实时份额）。

来源与日期语义
--------------
* 上交所按日归档接口。请求参数 ``STAT_DATE`` 是目标日；逐行只接受
  ``STAT_DATE == 目标日``。目标日尚未披露时返回空，不拿相邻日期补齐。
* 深交所 ETF 最新列表接口。份额的实际日期取自 ``metadata.cols.dqgm`` 中的
  本地化日期（如“期末总份额（万份，2026-12-16）”），**不取**
  ``metadata.subname``（那是页面抓取日）。该日期不等于目标日时整批拒绝。
* 深交所逐基金历史接口作为列表缺失时的单基金回退：在 ``size_date <= 目标日``
  的行里取最大日期，只有该最大日期恰好等于目标日才返回；目标日未披露时
  返回 ``None``，绝不拿旧日份额冒充。
* 所有 ``shares_date`` 都是份额归属日；所有原始规模单位均为“万份”。
  ``raw_value`` 保留万份数值，``shares``（份）= ``raw_value × 10000``。
  ``raw_tot_vol_wan`` / ``raw_dqgm`` / ``raw_current_size`` 保留接口单元格原文。
* 本模块只读上述官方披露，不含盘中快照、盘中估算值或规模估算，也没有任何凭证。

缓存
----
完整结果（沪深两所都成功且各自非空）按目标日写入
``CACHE_DIR/<YYYY-MM-DD>.json``，原子替换；进程内也按目标日缓存。
不完整、失败或损坏的结果不写/不读，仍可由调用方重试。读取磁盘时再次逐行
校验日期、来源、单位与换算，任何不一致都视为无效缓存。
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import html
import http.client
import json
import logging
import math
import os
import pathlib
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from decimal import Decimal, InvalidOperation

import config

LOGGER = logging.getLogger(__name__)

SSE_URL = "https://query.sse.com.cn/commonQuery.do"
SSE_REFERER = "https://www.sse.com.cn/"
SZSE_URL = "https://fund.szse.cn/api/report/ShowReport/data"
SZSE_REFERER = "https://fund.szse.cn/"
USER_AGENT = "Mozilla/5.0"
TIMEOUT_SECONDS = 25
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 0.5
MAX_SZSE_PAGES = 200

CACHE_DIR = config.CACHE_DIR / "etf_shares"
CACHE_SCHEMA = 2
TTL_HOURS = 12
_RAW_LOCAL = threading.local()


def _raw_begin() -> None:
    _RAW_LOCAL.hashes = []


def _raw_add(data: bytes) -> None:
    try:
        lst = getattr(_RAW_LOCAL, "hashes", None)
        if lst is None:
            lst = []
            _RAW_LOCAL.hashes = lst
        lst.append(hashlib.sha256(data).hexdigest())
    except Exception:  # noqa: BLE001
        pass


def _raw_take() -> list[str]:
    try:
        lst = list(getattr(_RAW_LOCAL, "hashes", []) or [])
        _RAW_LOCAL.hashes = []
        return lst
    except Exception:  # noqa: BLE001
        return []


def _canonical_hash(rows: dict, sources: dict) -> str:
    return hashlib.sha256(json.dumps({"rows": rows, "sources": sources}, ensure_ascii=False,
                                     sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

# 保护内存缓存、磁盘缓存和网络加载；get_shares 的历史回退也在此锁内。
_LOCK = threading.RLock()
#: 仅保存“沪深两所都成功且各自非空”的完整结果：target -> {code: record}
_MEMORY: dict[str, dict[str, dict]] = {}

_ISO_DATE_RE = re.compile(r"(?<!\d)(\d{4}-\d{2}-\d{2})(?!\d)")
_CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
_EXACT_CODE_RE = re.compile(r"^\d{6}$")
_SOURCE_BY_PREFIX = {"5": "SSE", "6": "SSE", "0": "SZSE", "1": "SZSE", "3": "SZSE"}
_SSE_PREFIXES = frozenset("56")
_SZSE_PREFIXES = frozenset("013")

__all__ = [
    "CACHE_DIR",
    "SharesFetchError",
    "clear_memory_cache",
    "fetch_sse_shares",
    "fetch_szse_history_shares",
    "fetch_szse_list_shares",
    "get_shares",
    "load_official_shares",
]


class SharesFetchError(RuntimeError):
    """官方份额接口请求失败或响应结构异常（可诊断，不静默降级）。"""


# ---------------------------------------------------------------------------
# 通用解析
# ---------------------------------------------------------------------------
def _normalize_target(target) -> str:
    """把目标日规范成 YYYY-MM-DD；非法输入抛 ValueError。"""
    if isinstance(target, dt.datetime):
        return target.date().isoformat()
    if isinstance(target, dt.date):
        return target.isoformat()
    if isinstance(target, str):
        text = target.strip()
        if _ISO_DATE_RE.fullmatch(text):
            try:
                return dt.date.fromisoformat(text).isoformat()
            except ValueError:
                pass
    raise ValueError(f"非法目标日：{target!r}（需 YYYY-MM-DD 或 datetime.date）")


def _clean_text(value) -> str:
    """去 HTML 标签/实体并压缩空白；用于名称、代码和带格式的单元格。"""
    if value is None:
        return ""
    text = html.unescape(str(value))
    text = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip()


def _normalize_code_arg(code) -> str | None:
    """调用方传入的代码必须是 6 位数字；允许首尾空白或整数形式。"""
    if code is None or isinstance(code, bool):
        return None
    text = str(code).strip()
    return text if _EXACT_CODE_RE.fullmatch(text) else None


def _extract_six_digit(value) -> str | None:
    """从 ``sys_key`` 等可能含 HTML/链接的单元格中取 6 位数字代码。"""
    if value is None:
        return None
    match = _CODE_RE.search(_clean_text(value))
    return match.group(1) if match else None


def _source_for_code(code: str) -> str | None:
    if not code or len(code) != 6 or not code.isdigit():
        return None
    return _SOURCE_BY_PREFIX.get(code[0])


def _date_prefix(value) -> str | None:
    text = _clean_text(value)
    match = _ISO_DATE_RE.match(text)
    if not match:
        return None
    try:
        return dt.date.fromisoformat(match.group(1)).isoformat()
    except ValueError:
        return None


def _dates_in_text(value) -> list[str]:
    out: list[str] = []
    for text in _ISO_DATE_RE.findall(str(value or "")):
        try:
            out.append(dt.date.fromisoformat(text).isoformat())
        except ValueError:
            continue
    return out


def _parse_wan(value) -> tuple[float, float] | None:
    """解析“万份”单元格 -> (raw_value, shares)。兼容 HTML、千分位逗号、空格。

    缺失、占位符（-- 等）、NaN/inf、负数或无法解析时返回 None。换算用 Decimal
    避免二进制浮点在 ×10000 后制造尾数噪声。
    """
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip()
    text = html.unescape(raw)
    text = re.sub(r"<[^>]*>", "", text).replace("\xa0", " ")
    text = re.sub(r"\s+", "", text).replace(",", "").replace("，", "")
    if not text or text in {"-", "--", "—", "－", "N/A", "null", "None"}:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    try:
        raw_value = float(dec)
        shares = float(dec * Decimal("10000"))
    except (InvalidOperation, ValueError, OverflowError):
        return None
    if not (math.isfinite(raw_value) and math.isfinite(shares)):
        return None
    return raw_value, shares


def _raw_decimal_text(value) -> str | None:
    """原始“万份”文本的规范十进制字符串（不经过二进制 float，供 oracle 精确复算）。"""
    if value is None or isinstance(value, bool):
        return None
    text = html.unescape(str(value).strip())
    text = re.sub(r"<[^>]*>", "", text).replace("\xa0", " ")
    text = re.sub(r"\s+", "", text).replace(",", "").replace("，", "")
    if not text or text in {"-", "--", "—", "－", "N/A", "null", "None"}:
        return None
    try:
        dec = Decimal(text)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec < 0:
        return None
    return format(dec, "f")


def _record_valid(code: str, rec, target: str, source: str) -> bool:
    """校验一条完整结果/缓存记录，防止错日、错源、错单位或坏数值被复用。"""
    if not isinstance(rec, dict):
        return False
    if rec.get("code") != code:
        return False
    if rec.get("shares_date") != target:
        return False
    if rec.get("shares_source") != source:
        return False
    if rec.get("raw_unit") != "万份":
        return False
    try:
        shares = float(rec["shares"])
        raw_value = float(rec["raw_value"])
    except (KeyError, TypeError, ValueError):
        return False
    if not (math.isfinite(shares) and math.isfinite(raw_value)):
        return False
    if shares < 0 or raw_value < 0:
        return False
    tolerance = max(1e-6, abs(shares) * 1e-12)
    return abs(shares - raw_value * 10000.0) <= tolerance


# ---------------------------------------------------------------------------
# 网络：urllib + 小重试
# ---------------------------------------------------------------------------
def _http_get_json(url: str, *, headers: dict[str, str] | None = None,
                   source: str = "交易所份额接口"):
    """GET 并解析 JSON；仅网络/解码错误小重试，最终抛 SharesFetchError。"""
    request_headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }
    if headers:
        request_headers.update(headers)
    attempts = max(1, int(MAX_ATTEMPTS))
    last_error: BaseException | None = None
    tried = 0
    for attempt in range(attempts):
        tried = attempt + 1
        try:
            req = urllib.request.Request(url, headers=request_headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
                raw = resp.read()
            _raw_add(raw)
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8-sig"))
        except urllib.error.HTTPError as exc:
            last_error = exc
            LOGGER.warning("%s 请求失败（第 %d/%d 次）：HTTPError: %s",
                           source, tried, attempts, exc)
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                break
        except (urllib.error.URLError, TimeoutError, OSError, ValueError,
                UnicodeError, EOFError, http.client.HTTPException, zlib.error) as exc:
            # json.JSONDecodeError / UnicodeDecodeError 都是 ValueError 子类；
            # 响应体被截断时 gzip.decompress 也可能抛 EOFError/OSError。
            last_error = exc
            LOGGER.warning("%s 请求失败（第 %d/%d 次）：%s: %s",
                           source, tried, attempts, type(exc).__name__, exc)
        if attempt + 1 < attempts:
            time.sleep(BACKOFF_SECONDS * (2 ** attempt))
    reason = f"{type(last_error).__name__}: {last_error}" if last_error else "未知错误"
    raise SharesFetchError(
        f"{source} 请求失败（尝试 {tried}/{attempts} 次）：{reason}") from last_error


def _request_json(url: str, *, referer: str, source: str):
    return _http_get_json(url, headers={"Referer": referer, "User-Agent": USER_AGENT},
                          source=source)


# ---------------------------------------------------------------------------
# 上交所按日归档
# ---------------------------------------------------------------------------
def _extract_sse_rows(obj) -> list:
    if not isinstance(obj, dict):
        raise SharesFetchError("上交所份额响应不是 JSON 对象")
    result = obj.get("result")
    page = obj.get("pageHelp")
    page_rows = page.get("data") if isinstance(page, dict) else None
    if isinstance(result, list) and result:
        return result
    if isinstance(page_rows, list) and page_rows:
        return page_rows
    if isinstance(result, list):
        return result
    if isinstance(page_rows, list):
        return page_rows
    raise SharesFetchError("上交所份额响应缺少 result/pageHelp.data 行数组")


def _parse_sse_rows(rows, target: str) -> dict[str, dict]:
    if not isinstance(rows, list):
        raise SharesFetchError("上交所份额响应行不是数组")
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = _extract_six_digit(row.get("SEC_CODE"))
        if not code or code[0] not in _SSE_PREFIXES:
            continue
        # 只接受接口行内的实际归属日 == 目标日；无日期/其它日期一律丢弃。
        if _date_prefix(row.get("STAT_DATE")) != target:
            continue
        parsed = _parse_wan(row.get("TOT_VOL"))
        if parsed is None:
            continue
        raw_value, shares = parsed
        raw_cell = str(row.get("TOT_VOL")).strip()
        rec = {
            "code": code,
            "shares": shares,
            "shares_date": target,
            "shares_source": "SSE",
            "raw_unit": "万份",
            "raw_value": raw_value,
            "raw_text": _raw_decimal_text(row.get("TOT_VOL")),
            "raw_tot_vol_wan": raw_cell,
        }
        name = _clean_text(row.get("SEC_NAME"))
        if name:
            rec["name"] = name
        out[code] = rec
    return out


def fetch_sse_shares(target) -> dict[str, dict]:
    """拉取上交所目标日归档，返回 ``{code: record}``；无目标日数据返回空。"""
    target_iso = _normalize_target(target)
    params = {
        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L",
        "STAT_DATE": target_iso,
        "isPagination": "true",
        "pageHelp.pageSize": 10000,
        "pageHelp.pageNo": 1,
        "pageHelp.beginPage": 1,
        "pageHelp.cacheSize": 1,
        "pageHelp.endPage": 1,
    }
    url = SSE_URL + "?" + urllib.parse.urlencode(params)
    obj = _request_json(url, referer=SSE_REFERER,
                        source=f"上交所ETF份额（目标日 {target_iso}）")
    rows = _extract_sse_rows(obj)
    return _parse_sse_rows(rows, target_iso)


# ---------------------------------------------------------------------------
# 深交所最新列表（按页）
# ---------------------------------------------------------------------------
def _szse_list_date(metadata) -> str | None:
    """只从 ``metadata.cols.dqgm`` 取唯一 ISO 日期；不使用 ``subname``。"""
    if not isinstance(metadata, dict):
        return None
    cols = metadata.get("cols")
    if not isinstance(cols, dict):
        return None
    cell = cols.get("dqgm")
    if not isinstance(cell, str):
        return None
    dates = sorted(set(_dates_in_text(cell)))
    return dates[0] if len(dates) == 1 else None


def _parse_szse_list_rows(rows, target: str) -> dict[str, dict]:
    """解析已由调用方确认份额日期 == target 的列表行。"""
    if not isinstance(rows, list):
        raise SharesFetchError("深交所列表 data 不是数组")
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = _extract_six_digit(row.get("sys_key"))
        if not code or code[0] not in _SZSE_PREFIXES:
            continue
        parsed = _parse_wan(row.get("dqgm"))
        if parsed is None:
            continue
        raw_value, shares = parsed
        raw_cell = str(row.get("dqgm")).strip()
        rec = {
            "code": code,
            "shares": shares,
            "shares_date": target,
            "shares_source": "SZSE",
            "raw_unit": "万份",
            "raw_value": raw_value,
            "raw_text": _raw_decimal_text(row.get("dqgm")),
            "raw_dqgm": raw_cell,
        }
        name = _clean_text(row.get("jjjcurl"))
        if name:
            rec["name"] = name
        out[code] = rec
    return out


def fetch_szse_list_shares(target) -> dict[str, dict]:
    """分页拉取深交所 ETF 最新列表；列表份额日期 != 目标日时返回空且不读后续页。"""
    target_iso = _normalize_target(target)
    records: dict[str, dict] = {}
    pagecount: int | None = None
    page = 1
    while pagecount is None or page <= pagecount:
        params = {
            "SHOWTYPE": "JSON",
            "CATALOGID": "1000_lf",
            "TABKEY": "tab1",
            "selectJjlb": "ETF",
            "PAGENO": page,
        }
        url = SZSE_URL + "?" + urllib.parse.urlencode(params)
        obj = _request_json(url, referer=SZSE_REFERER,
                            source=f"深交所ETF份额列表第{page}页（目标日 {target_iso}）")
        if not isinstance(obj, list) or not obj or not isinstance(obj[0], dict):
            raise SharesFetchError(f"深交所ETF份额列表第{page}页响应结构异常")
        block = obj[0]
        metadata = block.get("metadata")
        list_date = _szse_list_date(metadata)
        if list_date is None:
            raise SharesFetchError(
                f"深交所ETF份额列表第{page}页 metadata.cols.dqgm 未找到唯一份额日期")
        if pagecount is None:
            if list_date != target_iso:
                # 最新列表是别的日期：整批拒绝，不拿旧/其它日冒充目标日。
                return {}
            raw_pagecount = metadata.get("pagecount") if isinstance(metadata, dict) else None
            try:
                pagecount = int(raw_pagecount)
            except (TypeError, ValueError) as exc:
                raise SharesFetchError(
                    f"深交所ETF份额列表 metadata.pagecount 非法：{raw_pagecount!r}") from exc
            if pagecount < 0 or pagecount > MAX_SZSE_PAGES:
                raise SharesFetchError(f"深交所ETF份额列表页数异常：{pagecount}")
            if pagecount == 0:
                return {}
        elif list_date != target_iso:
            raise SharesFetchError(
                f"深交所ETF份额列表第{page}页日期 {list_date} != 目标日 {target_iso}；"
                "分页快照不一致，整批拒绝")
        rows = block.get("data")
        if not isinstance(rows, list):
            raise SharesFetchError(f"深交所ETF份额列表第{page}页缺少 data 数组")
        records.update(_parse_szse_list_rows(rows, target_iso))
        page += 1
    return records


# ---------------------------------------------------------------------------
# 深交所逐基金历史（可选回退）
# ---------------------------------------------------------------------------
def _parse_szse_history_rows(rows, code: str, target: str) -> dict | None:
    """选 size_date <= target 的最大日期；仅当最大日期 == target 才返回记录。"""
    if not isinstance(rows, list):
        raise SharesFetchError("深交所逐基金历史 data 不是数组")
    best: tuple[str, dict] | None = None
    best_raw: tuple[float, float, str] | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_code = _extract_six_digit(row.get("fund_code"))
        if row_code and row_code != code:
            continue
        size_date = _date_prefix(row.get("size_date"))
        if not size_date or size_date > target:
            continue
        parsed = _parse_wan(row.get("current_size"))
        if parsed is None:
            continue
        if best is None or size_date > best[0]:
            best = (size_date, row)
            best_raw = (parsed[0], parsed[1], str(row.get("current_size")).strip())
    if best is None or best[0] != target or best_raw is None:
        return None
    raw_value, shares, raw_cell = best_raw
    rec = {
        "code": code,
        "shares": shares,
        "shares_date": best[0],
        "shares_source": "SZSE",
        "raw_unit": "万份",
        "raw_value": raw_value,
        "raw_text": _raw_decimal_text(best[1].get("current_size")) if isinstance(best[1], dict) else None,
        "raw_current_size": raw_cell,
    }
    name = _clean_text(best[1].get("security_short_name"))
    if name:
        rec["name"] = name
    return rec


def fetch_szse_history_shares(code, target) -> dict | None:
    """深交所逐基金历史接口；目标日未正式披露返回 None（不用旧日冒充）。"""
    target_iso = _normalize_target(target)
    code_norm = _normalize_code_arg(code)
    if code_norm is None or code_norm[0] not in _SZSE_PREFIXES:
        return None
    params = {
        "SHOWTYPE": "JSON",
        "CATALOGID": "fund_jjgm",
        "TABKEY": "tab1",
        "loading": "first",
        "txtDm": code_norm,
    }
    url = SZSE_URL + "?" + urllib.parse.urlencode(params)
    obj = _request_json(url, referer=SZSE_REFERER,
                        source=f"深交所基金历史份额 {code_norm}（目标日 {target_iso}）")
    if not isinstance(obj, list) or not obj or not isinstance(obj[0], dict):
        raise SharesFetchError(f"深交所基金历史份额 {code_norm} 响应结构异常")
    rows = obj[0].get("data")
    if not isinstance(rows, list):
        raise SharesFetchError(f"深交所基金历史份额 {code_norm} 缺少 data 数组")
    return _parse_szse_history_rows(rows, code_norm, target_iso)


# ---------------------------------------------------------------------------
# 缓存与加载
# ---------------------------------------------------------------------------
def _copy_mapping(rows: dict[str, dict]) -> dict[str, dict]:
    return {str(code): dict(rec) for code, rec in rows.items() if isinstance(rec, dict)}


def _cache_path(target: str) -> pathlib.Path:
    return pathlib.Path(CACHE_DIR) / f"{target}.json"


def clear_memory_cache() -> None:
    """清空进程内完整缓存（主要供测试/诊断；不动磁盘缓存）。"""
    with _LOCK:
        _MEMORY.clear()


def _validate_source_rows(rows, target: str, source: str) -> dict[str, dict]:
    if not isinstance(rows, dict):
        raise SharesFetchError(f"{source} 份额取数结果不是 {{code: record}} 映射")
    out: dict[str, dict] = {}
    for raw_code, rec in rows.items():
        code = _normalize_code_arg(raw_code)
        if code is None or _source_for_code(code) != source:
            raise SharesFetchError(f"{source} 份额结果含非本所/非法代码：{raw_code!r}")
        if not _record_valid(code, rec, target, source):
            raise SharesFetchError(f"{source} 份额结果记录无效（代码 {code}，目标日 {target}）")
        out[code] = dict(rec)
    return out


def _read_cache(target: str, *, allow_expired: bool = False) -> dict[str, dict] | None:
    path = _cache_path(target)
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError) as exc:
        LOGGER.warning("官方份额缓存不可读，忽略 %s：%s: %s", path, type(exc).__name__, exc)
        return None

    def invalid(reason: str) -> None:
        LOGGER.warning("官方份额缓存不完整/不一致，忽略 %s：%s", path, reason)

    if not isinstance(obj, dict):
        invalid("顶层不是对象")
        return None
    if obj.get("schema_version") != CACHE_SCHEMA:
        invalid("schema_version 不符")
        return None
    if obj.get("target") != target:
        invalid("target 与请求不符")
        return None
    if not isinstance(obj.get("saved_at"), str) or not obj.get("saved_at"):
        invalid("saved_at 缺失")
        return None
    try:
        _saved = dt.datetime.fromisoformat(obj["saved_at"])
        _ttl = float(obj.get("ttl_hours") or TTL_HOURS)
        if (not allow_expired
                and dt.datetime.now().astimezone() - (_saved if _saved.tzinfo else _saved.astimezone())
                >= dt.timedelta(hours=_ttl)):
            invalid("超过TTL")
            return None
    except (TypeError, ValueError):
        invalid("saved_at 非法")
        return None
    sources = obj.get("sources")
    rows = obj.get("rows")
    if not isinstance(sources, dict) or not isinstance(rows, dict) or not rows:
        invalid("sources/rows 缺失")
        return None
    declared: dict[str, int] = {}
    for source in ("SSE", "SZSE"):
        info = sources.get(source)
        if not isinstance(info, dict) or info.get("ok") is not True:
            invalid(f"{source} 未标记成功")
            return None
        try:
            count = int(info.get("rows"))
        except (TypeError, ValueError):
            invalid(f"{source} 行数非法")
            return None
        if count <= 0:
            invalid(f"{source} 行数非正，非完整缓存")
            return None
        if info.get("shares_date") not in (None, target):
            invalid(f"{source} 份额日期不符")
            return None
        declared[source] = count
    validated: dict[str, dict] = {}
    actual = {"SSE": 0, "SZSE": 0}
    for raw_code, rec in rows.items():
        code = _normalize_code_arg(raw_code)
        source = _source_for_code(code) if code else None
        if code is None or str(raw_code) != code or source is None:
            invalid("rows 含非法代码")
            return None
        if not _record_valid(code, rec, target, source):
            invalid(f"记录 {code} 日期/来源/单位/数值无效")
            return None
        validated[code] = dict(rec)
        actual[source] += 1
    if actual["SSE"] <= 0 or actual["SZSE"] <= 0:
        invalid("rows 未同时包含沪深两所")
        return None
    if actual != declared:
        invalid(f"行数与 sources 声明不一致：{actual} != {declared}")
        return None
    _canon = _canonical_hash(validated, sources)
    if obj.get("canonical_payload_sha256") != _canon:
        invalid("canonical hash 不符")
        return None
    return validated


def load_cached_official_shares(target) -> dict[str, dict] | None:
    """读取某历史交易日的完整官方份额缓存（哈希/日期/来源严格校验，不受当前 TTL 限制）。

    只用于在目标 T 日份额尚未披露或接口失败时，按既有“份额最多滞后 1 个交易日”
    规则回退到 T-1/T-2 的**实际披露日**记录；记录自带 shares_date，不冒充 T。
    """
    target_iso = _normalize_target(target)
    with _LOCK:
        cached = _read_cache(target_iso, allow_expired=True)
    return _copy_mapping(cached) if cached is not None else None


def _write_cache(target: str, rows: dict[str, dict], sse_count: int, szse_count: int,
                 raw_hashes: list[str] | None = None) -> None:
    path = _cache_path(target)
    _sources = {
        "SSE": {"ok": True, "rows": sse_count, "shares_date": target,
                "endpoint": SSE_URL},
        "SZSE": {"ok": True, "rows": szse_count, "shares_date": target,
                 "endpoint": SZSE_URL},
    }
    _raw_hashes = list(raw_hashes or [])
    _raw_digest = (hashlib.sha256(json.dumps(_raw_hashes, separators=(",", ":")).encode()).hexdigest()
                   if _raw_hashes else None)
    payload = {
        "schema_version": CACHE_SCHEMA,
        "target": target,
        "saved_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "ttl_hours": TTL_HOURS,
        "canonicalization_version": "iia-etf-shares/2",
        "canonical_payload_sha256": _canonical_hash(rows, _sources),
        "raw_response_sha256": _raw_digest,
        "raw_response_hashes": _raw_hashes,
        "evidence_grade": ("normalized_snapshot" if _raw_digest else "legacy_cache"),
        "sources": _sources,
        "rows": rows,
    }
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target}.", suffix=".tmp",
                                        dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except (OSError, TypeError, ValueError) as exc:
        LOGGER.warning("官方份额完整缓存写入失败 %s：%s: %s", path, type(exc).__name__, exc)
    finally:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def _call_source(fetcher, target: str, source: str) -> dict[str, dict]:
    try:
        rows = fetcher(target)
    except SharesFetchError:
        raise
    except Exception as exc:  # noqa: BLE001 - 注入/底层异常统一为可诊断份额错误
        raise SharesFetchError(
            f"{source} 份额取数失败（目标日 {target}）：{type(exc).__name__}: {exc}") from exc
    return _validate_source_rows(rows, target, source)


def load_official_shares(target, *, force: bool = False,
                         sse_fetcher=None, szse_fetcher=None) -> dict[str, dict]:
    """按目标日加载沪深官方份额，返回 ``{code: record}`` 的全新副本。

    * 默认先查进程内完整缓存，再查磁盘完整缓存；``force=True`` 跳过两者重取网络。
    * ``sse_fetcher(target)`` / ``szse_fetcher(target)`` 可注入返回 ``{code: record}``
      的取数函数（用于离线测试）；默认是 :func:`fetch_sse_shares` /
      :func:`fetch_szse_list_shares`。
    * 任一取数抛错会向上抛 :class:`SharesFetchError`，不静默返回残缺映射。
    * 若某所合法地返回空映射（例如目标日尚未披露/历史日不在最新列表），返回
      实际取到的当日记录，但不写内存/磁盘缓存；只有两所都成功且各自非空才缓存。
    """
    target_iso = _normalize_target(target)
    with _LOCK:
        if not force:
            in_memory = _MEMORY.get(target_iso)
            if in_memory is not None:
                return _copy_mapping(in_memory)
            cached = _read_cache(target_iso)
            if cached is not None:
                _MEMORY[target_iso] = cached
                return _copy_mapping(cached)
        _raw_begin()
        sse_source = sse_fetcher if sse_fetcher is not None else fetch_sse_shares
        szse_source = szse_fetcher if szse_fetcher is not None else fetch_szse_list_shares
        sse_rows = _call_source(sse_source, target_iso, "SSE")
        szse_rows = _call_source(szse_source, target_iso, "SZSE")
        combined = dict(sse_rows)
        for code, rec in szse_rows.items():
            if code in combined:
                raise SharesFetchError(f"官方份额结果代码冲突：{code}")
            combined[code] = rec
        if sse_rows and szse_rows:
            _MEMORY[target_iso] = _copy_mapping(combined)
            _write_cache(target_iso, combined, len(sse_rows), len(szse_rows),
                         raw_hashes=_raw_take())
        elif sse_rows or szse_rows:
            LOGGER.warning(
                "目标日 %s 官方份额不完整（SSE=%d，SZSE=%d），不缓存为完整结果",
                target_iso, len(sse_rows), len(szse_rows))
        return _copy_mapping(combined)


def get_shares(code: str, target, *, allow_history: bool = True,
               official_rows: dict | None = None) -> dict | None:
    """返回单只 ETF 目标日正式披露的日度总份额记录；没有则 None。

    深交所代码在最新列表无当日记录时，默认用逐基金历史接口按同一目标日回退；
    回退同样只接受 ``size_date == target``。非沪深官方代码或日期非法（ValueError）
    不伪造结果。网络/响应异常抛 :class:`SharesFetchError`，由调用方记录并处理。
    """
    target_iso = _normalize_target(target)
    code_norm = _normalize_code_arg(code)
    if code_norm is None:
        return None
    source = _source_for_code(code_norm)
    if source is None:
        return None
    with _LOCK:
        rows = official_rows if official_rows is not None else load_official_shares(target_iso)
        rec = rows.get(code_norm)
        if rec is not None and _record_valid(code_norm, rec, target_iso, source):
            return dict(rec)
        if source == "SZSE" and allow_history:
            hist = fetch_szse_history_shares(code_norm, target_iso)
            if hist is not None and _record_valid(code_norm, hist, target_iso, "SZSE"):
                return dict(hist)
    return None
