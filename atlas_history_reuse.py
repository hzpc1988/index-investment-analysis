# -*- coding: utf-8 -*-
"""一次性扩展授权：仅 atlas/20261223 的 candidate_b / etf 历史真实留档复用。

用户于 2026-12-23 明确回复“执行”，批准把本次一次性授权扩展到
`.iia_traces/atlas-attempt-20261223-092259-10916`（2026-12-23 09:22–09:48）
中、仅 atlas/20261223 所需的 candidate_b 369 个与 ETF 8 个代码的 32 条缺失
成功回执的历史原始字节。

本模块严格只做这一件事：
* 读取独立的窄授权文件 ``atlas_history_reuse_authorization.json``；未授权、
  关闭、过期、作用域不是 atlas/20261223、已消费 → 一律不添加任何回执；
* 授权文件逐条列出允许的 raw SHA-256（candidate_b 369 条、ETF 32 条）；
  每条都回查历史 trace 事务与 raw 文件，逐条复核文件字节 SHA-256/大小/状态；
* 只在当前 trace 确实缺少该授权白名单内的成功 raw 时，把历史原始字节复制到
  当前 trace 的 raw/ 并生成合成回执；全部带
  ``reused=true, fresh=false, evidence_grade=historical_archive_reuse_authorized``
  与 ``历史真实留档复用（非本轮新抓取）`` 标签，绝不冒充本轮 fresh HTTP；
* 不改其他来源、其他报告/日期，不根据授权文件默认放开；
* 报告成功交付后写入独立消费账本并把实时授权文件 ``enabled=false`` 撤销，
  同一报告键与后续任何复跑都不能再用；
* 独立审计从报告旁的 ``calendar_sources/atlas_history_reuse_authorization.json``
  冻结副本重算：每个复用回执必须精确命中白名单条目、授权哈希/范围/时间窗/
  报告键全部一致，否则 fail-closed。
"""
from __future__ import annotations

import copy
import datetime as dt
import gzip
import hashlib
import json
import os
import pathlib
import stat
from typing import Any, Mapping

import calendar_source_reuse as CSR

BASE = pathlib.Path(__file__).resolve().parent
AUTH_FILENAME = "atlas_history_reuse_authorization.json"
CONSUMPTION_RELPATH = ("cache", "atlas_history_reuse_consumption.json")
AUTH_SCHEMA = "iia-atlas-history-reuse-authorization/1"
CONSUMPTION_SCHEMA = "iia-atlas-history-reuse-consumption/1"
ALLOWED_DOMAINS = ("candidate_b", "etf")


class HistoryReuseDenied(ValueError):
    """显式拒绝扩展复用；message 为可审计原因码。"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canon(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_hash(v: Any) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(d: dt.datetime) -> str:
    return d.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_ts(value: Any) -> dt.datetime:
    s = str(value or "").strip()
    if not s:
        raise ValueError("empty timestamp")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        raise ValueError("timezone required")
    return d.astimezone(dt.timezone.utc)


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(data)
        if path.exists():
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def authorization_path(root: Any = None) -> pathlib.Path:
    env = os.environ.get("IIA_ATLAS_HISTORY_REUSE_AUTHORIZATION", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    if root is not None:
        return pathlib.Path(root).expanduser().resolve() / AUTH_FILENAME
    return BASE / AUTH_FILENAME


def consumption_path(root: Any) -> pathlib.Path:
    return pathlib.Path(root).expanduser().resolve().joinpath(*CONSUMPTION_RELPATH)


def _read_consumption(root: Any) -> dict[str, Any]:
    p = consumption_path(root)
    if not p.is_file():
        return {"schema": CONSUMPTION_SCHEMA, "uses": []}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise HistoryReuseDenied(f"consumption_ledger_unreadable:{type(exc).__name__}") from exc
    if not isinstance(obj, dict) or obj.get("schema") != CONSUMPTION_SCHEMA or not isinstance(obj.get("uses"), list):
        raise HistoryReuseDenied("consumption_ledger_invalid")
    return obj


def _validate_trace_rel(value: Any) -> str:
    rel = str(value or "").replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel or any(p in ("", ".", "..") for p in rel.split("/")):
        raise HistoryReuseDenied("original_trace_rel_invalid")
    return rel


def _validate_entries(entries: Any, kind: str, allowed_sources: set[str],
                      original_trace_rel: str) -> None:
    if not isinstance(entries, list) or not entries:
        raise HistoryReuseDenied(f"authorization_entries_missing:{kind}")
    seen: set[Any] = set()
    for e in entries:
        if not isinstance(e, Mapping):
            raise HistoryReuseDenied(f"authorization_entry_not_object:{kind}")
        sha = str(e.get("raw_sha256") or "")
        if not _is_hash(sha):
            raise HistoryReuseDenied(f"authorization_entry_raw_sha_invalid:{kind}")
        if not isinstance(e.get("raw_bytes"), int) or isinstance(e.get("raw_bytes"), bool) or e["raw_bytes"] <= 0:
            raise HistoryReuseDenied(f"authorization_entry_raw_bytes_invalid:{kind}")
        tid = str(e.get("original_txn_id") or "")
        if not tid:
            raise HistoryReuseDenied(f"authorization_entry_txn_id_missing:{kind}")
        raw_path = str(e.get("original_raw_path") or "").replace("\\", "/")
        if not raw_path or raw_path.startswith("/") or ":" in raw_path or any(p in ("", ".", "..") for p in raw_path.split("/")):
            raise HistoryReuseDenied(f"authorization_entry_raw_path_invalid:{kind}")
        try:
            _parse_ts(e.get("original_fetched_at"))
        except ValueError as exc:
            raise HistoryReuseDenied(f"authorization_entry_time_invalid:{kind}") from exc
        src = str(e.get("source") or "")
        if src not in allowed_sources:
            raise HistoryReuseDenied(f"authorization_entry_source_not_allowed:{kind}:{src}")
        if kind == "candidate_b":
            if not src.startswith("candidate_b_"):
                raise HistoryReuseDenied("candidate_b_entry_source_mismatch")
            key = sha
        else:
            code = str(e.get("code") or "")
            if len(code) != 6 or not code.isdigit():
                raise HistoryReuseDenied("etf_entry_code_invalid")
            key = (code, src, sha)
        if key in seen:
            raise HistoryReuseDenied(f"authorization_entry_duplicate:{kind}")
        seen.add(key)


def _validate_auth_static(auth: Mapping[str, Any], root: Any) -> None:
    if auth.get("schema") != AUTH_SCHEMA:
        raise HistoryReuseDenied("authorization_schema_mismatch")
    if auth.get("enabled") is not True:
        raise HistoryReuseDenied("authorization_disabled")
    if auth.get("one_time") is not True:
        raise HistoryReuseDenied("authorization_not_one_time")
    for key in ("authorization_id", "authorized_by", "authorized_at"):
        if not isinstance(auth.get(key), str) or not auth.get(key, "").strip():
            raise HistoryReuseDenied(f"authorization_field_missing:{key}")
    try:
        _parse_ts(auth.get("authorized_at"))
    except ValueError as exc:
        raise HistoryReuseDenied("authorization_time_invalid") from exc
    scope = auth.get("scope")
    if not isinstance(scope, Mapping):
        raise HistoryReuseDenied("authorization_scope_missing")
    if scope.get("version") != "480":
        raise HistoryReuseDenied("authorization_version_scope_not_supported")
    root_p = pathlib.Path(root).expanduser().resolve()
    try:
        version = (root_p / "VERSION").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise HistoryReuseDenied("version_file_missing") from exc
    if str(scope.get("version") or "") != version:
        raise HistoryReuseDenied(f"authorization_version_mismatch:{version}")
    try:
        vf = _parse_ts(scope.get("valid_from"))
        vu = _parse_ts(scope.get("valid_until"))
    except ValueError as exc:
        raise HistoryReuseDenied("authorization_window_invalid") from exc
    if vf > vu:
        raise HistoryReuseDenied("authorization_window_invalid")
    keys = scope.get("allowed_report_keys")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
        raise HistoryReuseDenied("authorization_report_scope_missing")
    rel = _validate_trace_rel(scope.get("original_trace_rel"))
    domains = scope.get("allowed_domains")
    if not isinstance(domains, list) or set(str(x) for x in domains) != set(ALLOWED_DOMAINS):
        raise HistoryReuseDenied("authorization_domains_not_narrow")
    allowed_sources = scope.get("allowed_sources")
    if not isinstance(allowed_sources, list) or not allowed_sources or not all(isinstance(x, str) and x for x in allowed_sources):
        raise HistoryReuseDenied("authorization_sources_missing")
    allowed_sources_set = set(allowed_sources)
    _validate_entries(auth.get("candidate_b_entries"), "candidate_b", allowed_sources_set, rel)
    _validate_entries(auth.get("etf_entries"), "etf", allowed_sources_set, rel)
    counts = scope.get("expected_counts")
    if counts is not None:
        if not isinstance(counts, Mapping):
            raise HistoryReuseDenied("authorization_expected_counts_invalid")
        if int(counts.get("candidate_b") or -1) != len(auth["candidate_b_entries"]) \
                or int(counts.get("etf") or -1) != len(auth["etf_entries"]):
            raise HistoryReuseDenied("authorization_expected_counts_mismatch")


def _check_scope_and_consumption(auth: Mapping[str, Any], root: Any, report_key: str,
                                 now: dt.datetime | None = None) -> dt.datetime:
    _validate_auth_static(auth, root)
    scope = auth["scope"]
    if report_key not in scope.get("allowed_report_keys", []):
        raise HistoryReuseDenied("use_scope_not_authorized")
    now_dt = now or _now_utc()
    auth_at = _parse_ts(auth.get("authorized_at"))
    vf = _parse_ts(scope.get("valid_from"))
    vu = _parse_ts(scope.get("valid_until"))
    if auth_at > vf:
        raise HistoryReuseDenied("authorization_window_before_grant")
    if now_dt < vf or now_dt > vu:
        raise HistoryReuseDenied("authorization_expired_or_not_yet_valid")
    ledger = _read_consumption(root)
    if any(isinstance(u, Mapping) and str(u.get("report_key") or "") == report_key
           for u in ledger.get("uses") or []):
        raise HistoryReuseDenied("authorization_consumed_for_report")
    return now_dt


def _read_trace_transactions(trace_dir: pathlib.Path) -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for p in sorted(trace_dir.glob("transactions-*.jsonl")):
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(obj, dict) and obj.get("txn_id"):
                rows[str(obj["txn_id"])] = obj
    idx = trace_dir / "p1a_transactions.json"
    if idx.is_file():
        try:
            obj = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            obj = {}
        for row in (obj.get("transactions") if isinstance(obj, dict) else []) or []:
            if isinstance(row, dict) and row.get("txn_id") and str(row["txn_id"]) not in rows:
                rows[str(row["txn_id"])] = row
    return rows


def _effective_business(t: Mapping[str, Any], raw: bytes | None = None) -> str:
    """sse_eod 的 HTTP200 gzip JSON 含 kline 列表时按既有规则视作 ok（与旧账本一致）。"""
    b = str(t.get("business_status") or "")
    st = t.get("http_status")
    if (raw is not None and str(t.get("source") or "") == "sse_eod"
            and isinstance(st, int) and 200 <= st < 300 and not t.get("raw_redacted")):
        try:
            data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
            jo = json.loads(data.decode("utf-8"))
            if isinstance(jo, dict) and isinstance(jo.get("kline"), list):
                return "ok"
        except Exception:  # noqa: BLE001
            pass
    return b


def _success_txn(t: Mapping[str, Any], raw: bytes | None = None) -> bool:
    st = t.get("http_status")
    b = _effective_business(t, raw)
    ok_status = b in ("ok", "success", "no_data", "empty", "ok_empty", "ok_error_field") \
        and not b.startswith("error") and "http_" not in b
    err = str(t.get("error_type") or "")
    err_ok = (not err) or (str(t.get("source") or "") == "sse_eod" and b == "ok")
    return bool(isinstance(st, int) and 200 <= st < 300 and err_ok and ok_status
                and not t.get("raw_redacted"))


def _validate_original_entry(old_td: pathlib.Path, txns: Mapping[str, Mapping[str, Any]],
                             e: Mapping[str, Any], kind: str, allowed_sources: set[str],
                             cache: dict[tuple[str, str], tuple[dict[str, Any], bytes]]) -> tuple[dict[str, Any], bytes]:
    sha = str(e.get("raw_sha256") or "")
    tid = str(e.get("original_txn_id") or "")
    raw_path = str(e.get("original_raw_path") or "").replace("\\", "/")
    key = (tid, sha)
    if key in cache:
        return cache[key]
    t = txns.get(tid)
    if t is None:
        raise HistoryReuseDenied(f"original_transaction_missing:{tid}")
    checks = [
        (str(t.get("raw_response_sha256") or "") == sha, "original_transaction_raw_hash_mismatch"),
        (str(t.get("raw_path") or "").replace("\\", "/") == raw_path, "original_transaction_raw_path_mismatch"),
        (int(t.get("raw_response_bytes") or 0) == int(e.get("raw_bytes") or 0), "original_transaction_raw_bytes_mismatch"),
        (str(t.get("started_at") or t.get("ts_utc") or "") == str(e.get("original_fetched_at") or ""),
         "original_transaction_time_mismatch"),
        (str(t.get("source") or "") in allowed_sources, "original_transaction_source_not_allowed"),
        (str(t.get("source") or "") == str(e.get("source") or ""), "original_transaction_source_mismatch"),
    ]
    for ok, code in checks:
        if not ok:
            raise HistoryReuseDenied(f"{code}:{tid}")
    if kind == "candidate_b" and not str(t.get("source") or "").startswith("candidate_b_"):
        raise HistoryReuseDenied(f"candidate_b_source_mismatch:{tid}")
    rp = old_td.joinpath(*raw_path.split("/"))
    try:
        rp.resolve().relative_to(old_td)
    except ValueError as exc:
        raise HistoryReuseDenied(f"original_raw_path_escapes_trace:{tid}") from exc
    if not rp.is_file():
        raise HistoryReuseDenied(f"original_raw_file_missing:{tid}")
    raw = rp.read_bytes()
    if len(raw) != int(e.get("raw_bytes") or 0) or _sha(raw) != sha:
        raise HistoryReuseDenied(f"original_raw_file_hash_mismatch:{tid}")
    if not _success_txn(t, raw):
        raise HistoryReuseDenied(f"original_transaction_not_historical_success:{tid}")
    cache[key] = (dict(t), raw)
    return cache[key]


def _expected_candidate_b(root: pathlib.Path) -> set[str]:
    exp: set[str] = set()
    b_path = root / "cache" / "candidate_b" / "cn.json"
    if not b_path.is_file():
        return exp
    try:
        bo = json.loads(b_path.read_text(encoding="utf-8"))
        rs = bo.get("raw_sha256") or {}
        if isinstance(rs.get("sse_fund_list"), str) and _is_hash(rs["sse_fund_list"]):
            exp.add(rs["sse_fund_list"])
        for k in ("szse_fund_etf_pages", "szse_fund_list_pages", "szse_fund_list"):
            v = rs.get(k)
            if isinstance(v, list):
                exp.update(str(x) for x in v if _is_hash(str(x)))
        if isinstance(rs.get("csindex_query_by_index_code"), dict):
            exp.update(str(x) for x in rs["csindex_query_by_index_code"].values() if _is_hash(str(x)))
    except Exception:  # noqa: BLE001
        pass
    return exp


def _make_receipt(*, txn: Mapping[str, Any], raw: bytes, entry: Mapping[str, Any], domain: str,
                  code: str, auth: Mapping[str, Any], auth_bytes: bytes, scope: Mapping[str, Any],
                  report_key: str, old_rel: str, trace_dir: pathlib.Path, day: str,
                  reused_at: str) -> dict[str, Any]:
    import p1a_raw_receipts as PR  # 延迟导入，避免循环依赖

    sha = str(entry["raw_sha256"])
    safe_auth = "".join(c if c.isalnum() or c in "._-" else "_" for c in str(auth["authorization_id"]))
    raw_name = f"reuse-{safe_auth}-{domain}-{code + '-' if code else ''}{sha[:16]}.bin"
    target = trace_dir / "raw" / raw_name
    if not target.is_file() or _sha(target.read_bytes()) != sha:
        PR._atomic_write(target, raw)
    started = str(txn.get("started_at") or txn.get("ts_utc") or "")
    ended = str(txn.get("ended_at") or started)
    fp = str(txn.get("request_fingerprint_sha256") or "")
    if not PR._is_hash(fp):
        fp = PR._sha_bytes(PR._canonical_bytes({"url": str(txn.get("endpoint") or ""), "raw_sha256": sha,
                                                "original_txn_id": str(txn.get("txn_id") or "")}))
    canonical = str(txn.get("canonical_payload_sha256") or txn.get("raw_decoded_sha256") or sha)
    if not PR._is_hash(canonical):
        canonical = sha
    auth_sha = _sha(auth_bytes)
    reuse_block: dict[str, Any] = {
        "kind": "atlas_history_reuse",
        "label": CSR.REUSE_LABEL,
        "fresh": False,
        "transport": CSR.REUSE_TRANSPORT,
        "one_time": True,
        "authorization_id": str(auth.get("authorization_id") or ""),
        "authorized_by": str(auth.get("authorized_by") or ""),
        "authorized_at": str(auth.get("authorized_at") or ""),
        "authorization_file_sha256": auth_sha,
        "authorization_scope": copy.deepcopy(dict(scope)),
        "use_scope": {"report_key": report_key},
        "reused_at": reused_at,
        "original_fetch": {
            "txn_id": str(txn.get("txn_id") or ""),
            "trace_dir": old_rel,
            "raw_path": str(txn.get("raw_path") or "").replace("\\", "/"),
            "raw_sha256": sha,
            "raw_bytes": len(raw),
            "started_at": started,
            "ended_at": ended,
            "http_status": int(txn.get("http_status") or 200),
            "business_status": str(txn.get("business_status") or "ok"),
            "request_fingerprint_sha256": fp,
            "content_type": str(txn.get("response_content_type") or ""),
            "content_encoding": str(txn.get("response_content_encoding") or ""),
        },
        "archive": {"sha256": sha, "bytes": len(raw), "file": f"raw/{raw_name}"},
        "domain": domain,
        **({"code": code} if code else {}),
    }
    rid = (f"reuse:{safe_auth}:candidate_b:{sha[:16]}" if domain == "candidate_b"
           else f"reuse:{safe_auth}:etf:{code}:{str(txn.get('source') or '')}:{sha[:12]}")
    return {
        "receipt_id": rid,
        "domain": domain,
        "input_key": code if domain == "etf" else str(entry.get("input_key") or txn.get("input_key") or ""),
        "source": str(txn.get("source") or ""),
        "endpoint": str(txn.get("endpoint") or txn.get("url_path") or ""),
        "method": CSR.REUSE_METHOD,
        "request_fingerprint_sha256": fp,
        "request_params_redacted": {"payload_redacted": txn.get("request_payload_redacted"),
                                    "query_redacted": txn.get("query_redacted") or ""},
        "as_of": str(txn.get("as_of") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
        "data_date": str(txn.get("data_date") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
        "fetch_started_at": started,
        "fetch_ended_at": ended,
        # http_status=200 仅是历史原始抓取的观测值；reused/fresh/evidence_grade 明确非本轮 fresh。
        "http_status": int(txn.get("http_status") or 200),
        "business_status": _effective_business(txn, raw),
        "attempt_index": int(txn.get("attempt_index") or 1),
        "is_retry": bool(txn.get("is_retry")) or int(txn.get("attempt_index") or 1) > 1,
        "rate_limit_headers": txn.get("rate_limit_headers") if isinstance(txn.get("rate_limit_headers"), Mapping) else {},
        "pagination_complete": bool(txn.get("pagination_complete", True)),
        "parser_version": str(txn.get("parser_version") or "p1a-trace/1"),
        "unit_currency": str(txn.get("unit_currency") or ""),
        "raw_response_sha256": sha,
        "raw_response_bytes": len(raw),
        "raw_stored_sha256": sha,
        "raw_redacted": False,
        "raw_response_path": f"raw/{raw_name}",
        "canonical_payload_sha256": canonical,
        "canonicalization_version": PR.CANON_VERSION,
        "evidence_grade": CSR.REUSE_EVIDENCE_GRADE,
        "area": "cn",
        "success": True,
        "is_retry_attempt": int(txn.get("attempt_index") or 1) > 1,
        "page": txn.get("page"),
        "error_type": "",
        "reused": True,
        "fresh": False,
        "transport": CSR.REUSE_TRANSPORT,
        "provenance_label": CSR.REUSE_LABEL,
        "http_status_origin": "historical_capture:" + started,
        "authorization_id": str(auth.get("authorization_id") or ""),
        "authorized_by": str(auth.get("authorized_by") or ""),
        "authorized_at": str(auth.get("authorized_at") or ""),
        "authorization_file_sha256": auth_sha,
        "reuse_scope": {"report_key": report_key},
        "original_txn_id": str(txn.get("txn_id") or ""),
        "original_trace_dir": old_rel,
        "original_raw_path": str(txn.get("raw_path") or "").replace("\\", "/"),
        "original_fetched_at": started,
        "reuse": reuse_block,
    }


def apply_authorized_history_reuse(root: Any, out_dir: Any, trace_dir: Any, day: str,
                                   receipts: list[dict[str, Any]], exp: Mapping[str, Any], *,
                                   now: dt.datetime | None = None
                                   ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """为 atlas/20261223 补齐授权白名单内的 candidate_b / ETF 历史回执。

    返回 (new_receipts, summary)。任何拒绝/不匹配都返回空列表并在 summary.reason
    写明原因，不抛异常、不修改 receipts；只有全部逐条校验通过才生成复用回执。
    """
    root_p = pathlib.Path(root).resolve()
    out_p = pathlib.Path(out_dir).resolve()
    td = pathlib.Path(trace_dir).resolve()
    info: dict[str, Any] = {"used": False, "authorization_present": False, "added_candidate_b": [],
                            "added_etf": [], "counts": {"candidate_b": 0, "etf": 0}}
    if out_p.parent.name != "reports_atlas" or out_p.name != str(day):
        info["reason"] = "not_atlas_report_out"
        return [], info
    report_key = f"atlas/{out_p.name}"
    ap = authorization_path(root_p)
    if not ap.is_file():
        info["reason"] = "authorization_missing"
        return [], info
    info["authorization_present"] = True
    try:
        auth_bytes = ap.read_bytes()
        auth = json.loads(auth_bytes.decode("utf-8"))
        if not isinstance(auth, dict):
            raise HistoryReuseDenied("authorization_not_object")
    except Exception as exc:  # noqa: BLE001
        info["reason"] = str(exc) or type(exc).__name__
        return [], info
    try:
        now_dt = _check_scope_and_consumption(auth, root_p, report_key, now)
    except HistoryReuseDenied as exc:
        info["reason"] = str(exc)
        return [], info
    scope = auth["scope"]
    old_rel = _validate_trace_rel(scope.get("original_trace_rel"))
    old_td = (root_p / old_rel).resolve()
    try:
        old_td.relative_to(root_p)
    except ValueError:
        info["reason"] = "original_trace_rel_escapes_root"
        return [], info
    if not old_td.is_dir():
        info["reason"] = "original_trace_dir_missing"
        return [], info
    txns = _read_trace_transactions(old_td)
    allowed_sources = set(str(x) for x in scope.get("allowed_sources") or [])
    cache: dict[tuple[str, str], tuple[dict[str, Any], bytes]] = {}
    cb_entries: dict[str, Mapping[str, Any]] = {str(e["raw_sha256"]): e for e in auth["candidate_b_entries"]}
    etf_entries: dict[str, list[Mapping[str, Any]]] = {}
    for e in auth["etf_entries"]:
        etf_entries.setdefault(str(e["code"]), []).append(e)
    try:
        # 逐条校验全部白名单 raw：历史事务 + 历史 raw 文件精确 SHA-256/字节数/状态。
        for sha, e in cb_entries.items():
            _validate_original_entry(old_td, txns, e, "candidate_b", allowed_sources, cache)
        for code, entries in etf_entries.items():
            for e in entries:
                _validate_original_entry(old_td, txns, e, "etf", allowed_sources, cache)
    except HistoryReuseDenied as exc:
        info["reason"] = f"whitelist_validation_failed:{exc}"
        return [], info
    except Exception as exc:  # noqa: BLE001
        info["reason"] = f"whitelist_validation_exception:{type(exc).__name__}"
        return [], info
    reused_at = _iso(now_dt)
    info.update({
        "authorization_id": str(auth.get("authorization_id") or ""),
        "authorized_by": str(auth.get("authorized_by") or ""),
        "authorized_at": str(auth.get("authorized_at") or ""),
        "authorization_file_sha256": _sha(auth_bytes),
        "report_key": report_key,
        "original_trace_rel": old_rel,
    })
    b_expected = _expected_candidate_b(root_p)
    got_b = {str(r.get("raw_response_sha256") or "") for r in receipts
             if r.get("success") is True and r.get("domain") == "candidate_b"
             and _is_hash(str(r.get("raw_response_sha256") or ""))}
    got_b |= {str(r.get("canonical_payload_sha256") or "") for r in receipts
              if r.get("success") is True and r.get("domain") == "candidate_b"
              and _is_hash(str(r.get("canonical_payload_sha256") or ""))}
    missing_b = sorted(b_expected - got_b)
    unauthed_b = [sha for sha in missing_b if sha not in cb_entries]
    got_codes = {str(r.get("input_key") or "") for r in receipts
                 if r.get("success") is True and r.get("domain") == "etf"}
    exp_codes = {str(x) for x in (exp.get("etf_codes") or set())}
    missing_codes = sorted(exp_codes - got_codes)
    added: list[dict[str, Any]] = []
    added_b: list[str] = []
    added_etf: list[dict[str, str]] = []
    for sha in missing_b:
        e = cb_entries.get(sha)
        if e is None:
            continue
        txn, raw = cache[(str(e["original_txn_id"]), sha)]
        added.append(_make_receipt(txn=txn, raw=raw, entry=e, domain="candidate_b", code="",
                                   auth=auth, auth_bytes=auth_bytes, scope=scope,
                                   report_key=report_key, old_rel=old_rel, trace_dir=td,
                                   day=day, reused_at=reused_at))
        added_b.append(sha)
    for code in missing_codes:
        entries = etf_entries.get(code)
        if not entries:
            continue
        for e in entries:
            sha = str(e["raw_sha256"])
            txn, raw = cache[(str(e["original_txn_id"]), sha)]
            added.append(_make_receipt(txn=txn, raw=raw, entry=e, domain="etf", code=code,
                                       auth=auth, auth_bytes=auth_bytes, scope=scope,
                                       report_key=report_key, old_rel=old_rel, trace_dir=td,
                                       day=day, reused_at=reused_at))
            added_etf.append({"code": code, "source": str(e["source"]), "raw_sha256": sha})
    added_etf.sort(key=lambda x: (x["code"], x["source"], x["raw_sha256"]))
    info.update({
        "used": bool(added),
        "reason": ("applied" if added else
                   ("no_missing_authorized_sources" if not unauthed_b else "missing_sources_not_in_whitelist")),
        "added_candidate_b": sorted(added_b),
        "added_etf": added_etf,
        "counts": {"candidate_b": len(added_b), "etf": len(added_etf)},
        "missing_candidate_b_before": len(missing_b),
        "missing_candidate_b_not_in_whitelist": unauthed_b[:200],
        "missing_etf_codes_before": missing_codes,
    })
    if added:
        # 随报告归档的授权冻结副本（独立审计从该字节复核白名单，不依赖实时授权文件）。
        bundle = out_p / "calendar_sources"
        bundle.mkdir(parents=True, exist_ok=True)
        _atomic_write(bundle / AUTH_FILENAME, auth_bytes)
    return added, info


def mark_consumed(root: Any, report_key: str, out_dir: Any, *, now: dt.datetime | None = None) -> bool:
    """atlas 成功交付后：登记扩展授权消费并立即把实时授权文件置 disabled 撤销。"""
    root_p = pathlib.Path(root).resolve()
    out_p = pathlib.Path(out_dir).resolve()
    if report_key != f"atlas/{out_p.name}":
        return False
    ap = authorization_path(root_p)
    now_dt = now or _now_utc()
    if not ap.is_file():
        return False
    try:
        auth = json.loads(ap.read_text(encoding="utf-8"))
        if not isinstance(auth, dict):
            return False
    except Exception:  # noqa: BLE001
        return False
    try:
        ledger = _read_consumption(root_p)
    except HistoryReuseDenied:
        ledger = {"schema": CONSUMPTION_SCHEMA, "uses": []}
    changed = False
    if not any(isinstance(u, Mapping) and str(u.get("report_key") or "") == report_key
               for u in ledger.get("uses") or []):
        summary: dict[str, Any] = {}
        lp = out_p / "p1a_raw_receipts.json"
        if lp.is_file():
            try:
                led = json.loads(lp.read_text(encoding="utf-8"))
                if isinstance(led, dict) and isinstance(led.get("atlas_history_reuse"), dict):
                    summary = led["atlas_history_reuse"]
            except Exception:  # noqa: BLE001
                summary = {}
        entry: dict[str, Any] = {
            "report_key": report_key,
            "authorization_id": str(summary.get("authorization_id") or auth.get("authorization_id") or ""),
            "consumed_at": _iso(now_dt),
            "counts": summary.get("counts") or {"candidate_b": 0, "etf": 0},
            "used": bool(summary.get("used")),
        }
        sp = out_p / "seal.json"
        if sp.is_file():
            entry["seal_sha256"] = _sha(sp.read_bytes())
        ledger.setdefault("uses", []).append(entry)
        ledger["schema"] = CONSUMPTION_SCHEMA
        _atomic_write(consumption_path(root_p), _canon(ledger) + b"\n")
        changed = True
    if auth.get("enabled") is not False:
        auth["enabled"] = False
        auth["revoked_at"] = _iso(now_dt)
        auth["revoked_reason"] = f"consumed_once:{report_key}"
        _atomic_write(ap, (json.dumps(auth, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        changed = True
    return changed


def verify_out_dir(root: Any, out_dir: Any, ledger: Mapping[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """独立审计：重算扩展复用回执与报告旁冻结授权副本/白名单是否精确一致。"""
    root_p = pathlib.Path(root).resolve()
    out_p = pathlib.Path(out_dir).resolve()
    bad: list[str] = []
    receipts = ledger.get("receipts") if isinstance(ledger, Mapping) and isinstance(ledger.get("receipts"), list) else []
    ext: list[Mapping[str, Any]] = []
    for r in receipts:
        if not isinstance(r, Mapping):
            continue
        reuse = r.get("reuse") if isinstance(r.get("reuse"), Mapping) else {}
        if reuse.get("kind") == "atlas_history_reuse" or (
                r.get("reused") is True and str(r.get("domain") or "") in ALLOWED_DOMAINS):
            ext.append(r)
    declared = ledger.get("atlas_history_reuse") if isinstance(ledger, Mapping) else None
    if not ext:
        if isinstance(declared, Mapping) and (declared.get("added_candidate_b") or declared.get("added_etf")):
            bad.append("history_reuse_summary_without_receipts")
        return bad, {}
    report_key = f"atlas/{out_p.name}"
    bundle_auth = out_p / "calendar_sources" / AUTH_FILENAME
    if not bundle_auth.is_file():
        bad.append("history_reuse_authorization_bundle_missing")
        return bad, {}
    try:
        auth_bytes = bundle_auth.read_bytes()
        auth = json.loads(auth_bytes.decode("utf-8"))
        if not isinstance(auth, dict):
            raise ValueError("not object")
        _validate_auth_static(auth, root_p)
    except Exception as exc:  # noqa: BLE001
        bad.append(f"history_reuse_bundle_authorization_invalid:{exc}")
        return bad, {}
    if report_key not in (auth.get("scope") or {}).get("allowed_report_keys", []):
        bad.append("history_reuse_report_key_not_authorized")
    auth_sha = _sha(auth_bytes)
    vf = _parse_ts((auth.get("scope") or {}).get("valid_from"))
    vu = _parse_ts((auth.get("scope") or {}).get("valid_until"))
    auth_at = _parse_ts(auth.get("authorized_at"))
    cb_map = {str(e["raw_sha256"]): e for e in auth["candidate_b_entries"]}
    etf_map: dict[tuple[str, str, str], Mapping[str, Any]] = {
        (str(e["code"]), str(e["source"]), str(e["raw_sha256"])): e for e in auth["etf_entries"]
    }
    cb_seen: list[str] = []
    etf_seen: list[dict[str, str]] = []
    for r in ext:
        rid = str(r.get("receipt_id") or "")
        dom = str(r.get("domain") or "")
        if dom not in ALLOWED_DOMAINS:
            bad.append(f"history_reuse_domain_not_allowed:{rid}:{dom}")
            continue
        if r.get("success") is not True:
            bad.append(f"history_reuse_receipt_not_success:{rid}")
        if r.get("evidence_grade") != CSR.REUSE_EVIDENCE_GRADE:
            bad.append(f"history_reuse_grade_mismatch:{rid}")
        if r.get("reused") is not True or r.get("fresh") is not False:
            bad.append(f"history_reuse_flags_invalid:{rid}")
        if r.get("provenance_label") != CSR.REUSE_LABEL:
            bad.append(f"history_reuse_label_mismatch:{rid}")
        reuse = r.get("reuse") if isinstance(r.get("reuse"), Mapping) else {}
        if reuse.get("kind") != "atlas_history_reuse" or reuse.get("fresh") is not False \
                or reuse.get("transport") != CSR.REUSE_TRANSPORT or reuse.get("one_time") is not True:
            bad.append(f"history_reuse_evidence_flags_invalid:{rid}")
        bad.extend(CSR.verify_receipt_record(r))
        if str(r.get("authorization_file_sha256") or "") != auth_sha:
            bad.append(f"history_reuse_receipt_auth_hash_mismatch:{rid}")
        if str(reuse.get("authorization_file_sha256") or "") != auth_sha:
            bad.append(f"history_reuse_evidence_auth_hash_mismatch:{rid}")
        if str(r.get("authorization_id") or "") != str(auth.get("authorization_id") or ""):
            bad.append(f"history_reuse_auth_id_mismatch:{rid}")
        if str(r.get("authorized_by") or "") != str(auth.get("authorized_by") or ""):
            bad.append(f"history_reuse_authorized_by_mismatch:{rid}")
        if str(r.get("authorized_at") or "") != str(auth.get("authorized_at") or ""):
            bad.append(f"history_reuse_authorized_at_mismatch:{rid}")
        if r.get("reuse_scope") != {"report_key": report_key}:
            bad.append(f"history_reuse_scope_mismatch:{rid}")
        if reuse.get("use_scope") != {"report_key": report_key}:
            bad.append(f"history_reuse_evidence_scope_mismatch:{rid}")
        try:
            reused_at = _parse_ts(reuse.get("reused_at"))
            if auth_at > reused_at or reused_at < vf or reused_at > vu:
                bad.append(f"history_reuse_outside_authorization_window:{rid}")
        except Exception:  # noqa: BLE001
            bad.append(f"history_reuse_time_invalid:{rid}")
        sha = str(r.get("raw_response_sha256") or "")
        orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
        if dom == "candidate_b":
            e = cb_map.get(sha)
            if e is None:
                bad.append(f"history_reuse_candidate_b_not_whitelisted:{rid}")
            else:
                for key in ("original_txn_id", "original_raw_path", "original_fetched_at"):
                    if str(r.get(key) or "") != str(e.get(key) or ""):
                        bad.append(f"history_reuse_candidate_b_{key}_mismatch:{rid}")
                if str(orig.get("txn_id") or "") != str(e.get("original_txn_id") or ""):
                    bad.append(f"history_reuse_candidate_b_original_txn_mismatch:{rid}")
                if str(orig.get("raw_path") or "") != str(e.get("original_raw_path") or ""):
                    bad.append(f"history_reuse_candidate_b_original_raw_path_mismatch:{rid}")
                if str(r.get("source") or "") != str(e.get("source") or ""):
                    bad.append(f"history_reuse_candidate_b_source_mismatch:{rid}")
                cb_seen.append(sha)
        else:
            code = str(r.get("input_key") or "")
            src = str(r.get("source") or "")
            e = etf_map.get((code, src, sha))
            if e is None:
                bad.append(f"history_reuse_etf_not_whitelisted:{rid}:{code}:{src}")
            else:
                for key in ("original_txn_id", "original_raw_path", "original_fetched_at"):
                    if str(r.get(key) or "") != str(e.get(key) or ""):
                        bad.append(f"history_reuse_etf_{key}_mismatch:{rid}")
                if str(orig.get("txn_id") or "") != str(e.get("original_txn_id") or ""):
                    bad.append(f"history_reuse_etf_original_txn_mismatch:{rid}")
                if str(orig.get("raw_path") or "") != str(e.get("original_raw_path") or ""):
                    bad.append(f"history_reuse_etf_original_raw_path_mismatch:{rid}")
                etf_seen.append({"code": code, "source": src, "raw_sha256": sha})
    cb_seen_sorted = sorted(set(cb_seen))
    etf_seen_sorted = sorted({(x["code"], x["source"], x["raw_sha256"]) for x in etf_seen})
    etf_seen_out = [{"code": c, "source": s, "raw_sha256": h} for c, s, h in etf_seen_sorted]
    if len(cb_seen) != len(cb_seen_sorted):
        bad.append("history_reuse_candidate_b_duplicate_receipt")
    if len(etf_seen) != len(etf_seen_sorted):
        bad.append("history_reuse_etf_duplicate_receipt")
    if not isinstance(declared, Mapping):
        bad.append("history_reuse_summary_missing")
    else:
        if declared.get("used") is not True:
            bad.append("history_reuse_summary_used_not_true")
        if str(declared.get("authorization_id") or "") != str(auth.get("authorization_id") or ""):
            bad.append("history_reuse_summary_authorization_id_mismatch")
        if str(declared.get("authorization_file_sha256") or "") != auth_sha:
            bad.append("history_reuse_summary_authorization_hash_mismatch")
        if str(declared.get("report_key") or "") != report_key:
            bad.append("history_reuse_summary_report_key_mismatch")
        if str(declared.get("original_trace_rel") or "") != str((auth.get("scope") or {}).get("original_trace_rel") or ""):
            bad.append("history_reuse_summary_trace_mismatch")
        if sorted(str(x) for x in (declared.get("added_candidate_b") or [])) != cb_seen_sorted:
            bad.append("history_reuse_summary_candidate_b_mismatch")
        if declared.get("added_etf") != etf_seen_out:
            bad.append("history_reuse_summary_etf_mismatch")
        if (declared.get("counts") or {}) != {"candidate_b": len(cb_seen), "etf": len(etf_seen)}:
            bad.append("history_reuse_summary_counts_mismatch")
    summary = {
        "verified": not bad,
        "authorization_id": auth.get("authorization_id"),
        "authorized_by": auth.get("authorized_by"),
        "authorized_at": auth.get("authorized_at"),
        "authorization_file_sha256": auth_sha,
        "report_key": report_key,
        "original_trace_rel": (auth.get("scope") or {}).get("original_trace_rel"),
        "reused_candidate_b_receipts": len(cb_seen),
        "reused_etf_receipts": len(etf_seen),
        "reused_etf_codes": sorted({x["code"] for x in etf_seen}),
        "non_fresh": True,
    }
    return bad, summary
