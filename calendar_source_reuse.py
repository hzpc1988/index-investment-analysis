# -*- coding: utf-8 -*-
"""一次性授权：官方日历来源的历史真实留档复用（非本轮新抓取）。

本模块只为用户逐次、明确授权的一次例外服务，默认 fail-closed：

* 仅当 ``calendar_source_reuse_authorization.json`` 存在、``enabled=true``、
  ``one_time=true``、未过期、当前报告 ``report_key`` 在授权白名单内、来源 URL /
  role / 精确 raw sha256 全部匹配时，才允许在某次真实 HTTP 抓取失败后复用历史
  已成功抓取的原始字节；
* 历史原始字节必须能从原始 trace 的 raw 路径读取，且文件大小、SHA-256 与历史
  事务的 wire hash 完全一致；原始 trace 事务的 endpoint / txn_id / started_at /
  raw_path / raw_sha256 / HTTP 状态也逐项核对；
* 复用来源永远带 ``reused=true``、``fresh=false`` 与
  ``历史真实留档复用（非本轮新抓取）`` 标签；``http_status=200`` 只是历史原始
  响应的观测值（``http_status_origin`` 指向原抓取时间），本轮真实 HTTP 尝试
  仍以失败记录保留在 capture 的 ``attempts`` 中；
* 每份报告的 ``report_key`` 成功交付（封存）后写入本机消费账本，同一报告键
  不再允许第二次复用；授权本身也有截止时间，过期即拒绝；
* 没有授权文件、关闭开关、篡改哈希、越权报告键/版本、消费已用尽 → 拒绝。
  不修改其它来源的抓取/校验路径，也不为将来留下默认复用。
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import os
import pathlib
import stat
from typing import Any, Mapping

BASE = pathlib.Path(__file__).resolve().parent
AUTH_FILENAME = "calendar_source_reuse_authorization.json"
REUSE_AUTH_FILENAME = "reuse_authorization.json"
CONSUMPTION_RELPATH = ("cache", "calendar_source_reuse_consumption.json")
AUTH_SCHEMA = "iia-calendar-source-reuse-authorization/1"
CONSUMPTION_SCHEMA = "iia-calendar-source-reuse-consumption/1"
REUSE_LABEL = "历史真实留档复用（非本轮新抓取）"
REUSE_TRANSPORT = "historical_archive_reuse"
REUSE_EVIDENCE_GRADE = "historical_archive_reuse_authorized"
REUSE_METHOD = "HISTORICAL_ARCHIVE_REUSE"


class ReuseDenied(ValueError):
    """显式拒绝复用；message 为可审计的拒绝原因码（不包含敏感信息）。"""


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


def authorization_path(root: Any = None) -> pathlib.Path:
    """授权文件定位：显式环境变量优先；否则仅从给定 root 读取（不回退到仓库默认）。"""
    env = os.environ.get("IIA_CALENDAR_REUSE_AUTHORIZATION", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    if root is not None:
        return pathlib.Path(root).expanduser().resolve() / AUTH_FILENAME
    return BASE / AUTH_FILENAME


def consumption_path(root: Any) -> pathlib.Path:
    root = pathlib.Path(root).expanduser().resolve()
    return root.joinpath(*CONSUMPTION_RELPATH)


def _load_auth(root: Any) -> tuple[dict[str, Any], bytes, pathlib.Path]:
    p = authorization_path(root)
    if not p.is_file():
        raise ReuseDenied("authorization_missing")
    try:
        raw = p.read_bytes()
        obj = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ReuseDenied(f"authorization_unreadable:{type(exc).__name__}") from exc
    if not isinstance(obj, dict):
        raise ReuseDenied("authorization_not_object")
    return obj, raw, p


def _validate_auth_static(auth: Mapping[str, Any], root: Any) -> None:
    if auth.get("schema") != AUTH_SCHEMA:
        raise ReuseDenied("authorization_schema_mismatch")
    if auth.get("enabled") is not True:
        raise ReuseDenied("authorization_disabled")
    if auth.get("one_time") is not True:
        raise ReuseDenied("authorization_not_one_time")
    for key in ("authorization_id", "authorized_by", "authorized_at"):
        if not isinstance(auth.get(key), str) or not auth.get(key, "").strip():
            raise ReuseDenied(f"authorization_field_missing:{key}")
    try:
        _parse_ts(auth.get("authorized_at"))
    except ValueError as exc:
        raise ReuseDenied("authorization_time_invalid") from exc
    scope = auth.get("scope")
    if not isinstance(scope, Mapping):
        raise ReuseDenied("authorization_scope_missing")
    if scope.get("version") != "480":
        raise ReuseDenied("authorization_version_scope_not_supported")
    root_p = pathlib.Path(root).expanduser().resolve()
    try:
        version = (root_p / "VERSION").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ReuseDenied("version_file_missing") from exc
    if str(scope.get("version") or "") != version:
        raise ReuseDenied(f"authorization_version_mismatch:{version}")
    try:
        vf = _parse_ts(scope.get("valid_from"))
        vu = _parse_ts(scope.get("valid_until"))
    except ValueError as exc:
        raise ReuseDenied("authorization_window_invalid") from exc
    if vf > vu:
        raise ReuseDenied("authorization_window_invalid")
    keys = scope.get("allowed_report_keys")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
        raise ReuseDenied("authorization_report_scope_missing")
    if not isinstance(auth.get("sources"), list) or not auth["sources"]:
        raise ReuseDenied("authorization_sources_missing")


def _read_consumption(root: Any) -> dict[str, Any]:
    p = consumption_path(root)
    if not p.is_file():
        return {"schema": CONSUMPTION_SCHEMA, "uses": []}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ReuseDenied(f"consumption_ledger_unreadable:{type(exc).__name__}") from exc
    if not isinstance(obj, dict) or obj.get("schema") != CONSUMPTION_SCHEMA or not isinstance(obj.get("uses"), list):
        raise ReuseDenied("consumption_ledger_invalid")
    return obj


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


def _read_original_transactions(trace_dir: pathlib.Path) -> list[dict[str, Any]]:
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
    return list(rows.values())


def _resolve_original(root: Any, entry: Mapping[str, Any]) -> tuple[pathlib.Path, dict[str, Any], bytes]:
    root_p = pathlib.Path(root).expanduser().resolve()
    rel = str(entry.get("original_trace_rel") or "").replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel or any(part in ("", ".", "..") for part in rel.split("/")):
        raise ReuseDenied("original_trace_rel_invalid")
    td = (root_p / rel).resolve()
    try:
        td.relative_to(root_p)
    except ValueError as exc:
        raise ReuseDenied("original_trace_rel_escapes_root") from exc
    if not td.is_dir():
        raise ReuseDenied("original_trace_dir_missing")
    txns = _read_original_transactions(td)
    tid = str(entry.get("original_txn_id") or "")
    tx = next((t for t in txns if str(t.get("txn_id") or "") == tid), None)
    if tx is None:
        raise ReuseDenied("original_transaction_missing")
    url = str(entry.get("url") or "")
    sha = str(entry.get("raw_sha256") or "")
    raw_path = str(entry.get("original_raw_path") or "")
    checks = [
        (str(tx.get("endpoint") or "") == url, "original_transaction_url_mismatch"),
        (str(tx.get("raw_path") or "") == raw_path, "original_transaction_raw_path_mismatch"),
        (str(tx.get("raw_response_sha256") or "") == sha, "original_transaction_raw_hash_mismatch"),
        (int(tx.get("raw_response_bytes") or 0) == int(entry.get("raw_bytes") or 0), "original_transaction_raw_bytes_mismatch"),
        (tx.get("http_status") == 200, "original_transaction_http_status_not_200"),
        (int(tx.get("http_status") or 0) == int(entry.get("original_http_status") or 200), "original_transaction_http_status_mismatch"),
        (str(tx.get("business_status") or "") in ("ok", "success"), "original_transaction_business_status_not_ok"),
        (not str(tx.get("error_type") or ""), "original_transaction_has_error"),
        (not bool(tx.get("raw_redacted")), "original_transaction_raw_redacted"),
        (str(tx.get("started_at") or tx.get("ts_utc") or "") == str(entry.get("original_fetched_at") or ""),
         "original_transaction_time_mismatch"),
    ]
    for ok, code in checks:
        if not ok:
            raise ReuseDenied(code)
    if not raw_path or raw_path.startswith("/") or ".." in raw_path.split("/") or "\\" in raw_path:
        raise ReuseDenied("original_raw_path_invalid")
    rp = td.joinpath(*raw_path.split("/"))
    try:
        rp.resolve().relative_to(td)
    except ValueError as exc:
        raise ReuseDenied("original_raw_path_escapes_trace") from exc
    if not rp.is_file():
        raise ReuseDenied("original_raw_file_missing")
    raw = rp.read_bytes()
    if _sha(raw) != sha or len(raw) != int(entry.get("raw_bytes") or 0):
        raise ReuseDenied("original_raw_file_hash_mismatch")
    return td, tx, raw


def try_reuse_source(root: Any, *, url: str, role: str, use_scope: Mapping[str, Any],
                     now: dt.datetime | None = None) -> dict[str, Any]:
    """尝试为当前报告读取并校验一次性授权复用来源；任何不满足均抛 ReuseDenied。"""
    root_p = pathlib.Path(root).expanduser().resolve()
    auth, auth_bytes, auth_path = _load_auth(root_p)
    _validate_auth_static(auth, root_p)
    scope = auth["scope"]
    report_key = str((use_scope or {}).get("report_key") or "")
    if not report_key or report_key not in scope.get("allowed_report_keys", []):
        raise ReuseDenied("use_scope_not_authorized")
    now_dt = now or _now_utc()
    try:
        vf = _parse_ts(scope.get("valid_from"))
        vu = _parse_ts(scope.get("valid_until"))
        auth_at = _parse_ts(auth.get("authorized_at"))
    except ValueError as exc:
        raise ReuseDenied("authorization_time_invalid") from exc
    if auth_at > vf:
        raise ReuseDenied("authorization_window_before_grant")
    if now_dt < vf or now_dt > vu:
        raise ReuseDenied("authorization_expired_or_not_yet_valid")
    try:
        consumed = _read_consumption(root_p)
    except ReuseDenied:
        raise
    if any(isinstance(u, Mapping) and str(u.get("report_key") or "") == report_key
           for u in consumed.get("uses") or []):
        raise ReuseDenied("authorization_consumed_for_report")
    entry = next((e for e in auth.get("sources") or []
                  if isinstance(e, Mapping) and str(e.get("url") or "") == str(url)
                  and str(e.get("role") or role) == role), None)
    if entry is None:
        raise ReuseDenied("source_not_authorized")
    try:
        _parse_ts(entry.get("original_fetched_at"))
    except ValueError as exc:
        raise ReuseDenied("authorization_original_time_invalid") from exc
    if not _is_hash(entry.get("raw_sha256")):
        raise ReuseDenied("authorization_raw_sha_invalid")
    td, tx, raw = _resolve_original(root_p, entry)
    orig_fetch: dict[str, Any] = {
        "txn_id": str(tx.get("txn_id") or ""),
        "trace_dir": td.relative_to(root_p).as_posix(),
        "raw_path": str(tx.get("raw_path") or ""),
        "raw_sha256": str(tx.get("raw_response_sha256") or ""),
        "raw_bytes": int(tx.get("raw_response_bytes") or len(raw)),
        "started_at": str(tx.get("started_at") or tx.get("ts_utc") or ""),
        "ended_at": str(tx.get("ended_at") or ""),
        "http_status": 200,
        "business_status": str(tx.get("business_status") or "ok"),
        "request_fingerprint_sha256": str(tx.get("request_fingerprint_sha256") or ""),
        "content_type": str(tx.get("response_content_type") or "text/html"),
        "content_encoding": str(tx.get("response_content_encoding") or ""),
    }
    reuse: dict[str, Any] = {
        "label": REUSE_LABEL,
        "fresh": False,
        "transport": REUSE_TRANSPORT,
        "one_time": True,
        "authorization_id": str(auth.get("authorization_id") or ""),
        "authorized_by": str(auth.get("authorized_by") or ""),
        "authorized_at": str(auth.get("authorized_at") or ""),
        "authorization_file_sha256": _sha(auth_bytes),
        "authorization_scope": copy.deepcopy(dict(scope)),
        "use_scope": dict(use_scope),
        "reused_at": _iso(now_dt),
        "original_fetch": orig_fetch,
        "archive": {"sha256": orig_fetch["raw_sha256"], "bytes": len(raw)},
    }
    return {"raw": raw, "auth": auth, "auth_bytes": auth_bytes, "auth_path": str(auth_path),
            "entry": dict(entry), "reuse": reuse, "txn": tx}


def verify_reuse_source(src: Mapping[str, Any], *, bundle_dir: Any, root: Any
                        ) -> tuple[list[str], list[str], dict[str, Any]]:
    """独立校验报告里一个复用来源的授权快照/原始字节哈希/历史事务证据。

    返回 (failures, warnings, summary)。不访问网络，不把失败吞成成功。
    """
    fails: list[str] = []
    warns: list[str] = []
    summary: dict[str, Any] = {}
    role = str(src.get("role") or "")
    url = str(src.get("url") or "")
    fetch = src.get("fetch") if isinstance(src.get("fetch"), Mapping) else {}
    raw_sha = str(fetch.get("raw_sha256") or "")
    summary.update({"role": role, "url": url, "reused": True, "fresh": False,
                    "raw_sha256": raw_sha, "http_status": fetch.get("http_status")})
    if fetch.get("ok") is not True:
        fails.append(f"reuse_fetch_not_ok:{role}")
    if fetch.get("reused") is not True:
        fails.append(f"reuse_flag_missing:{role}")
    if fetch.get("fresh") is not False:
        fails.append(f"reuse_fresh_flag_not_false:{role}")
    if fetch.get("transport") != REUSE_TRANSPORT:
        fails.append(f"reuse_transport_mismatch:{role}")
    if fetch.get("provenance_label") != REUSE_LABEL:
        fails.append(f"reuse_label_mismatch:{role}")
    if fetch.get("error") is not None:
        fails.append(f"reuse_fetch_error_present:{role}")
    reuse = fetch.get("reuse") if isinstance(fetch.get("reuse"), Mapping) else {}
    if not reuse:
        fails.append(f"reuse_evidence_missing:{role}")
        return fails, warns, summary
    if reuse.get("label") != REUSE_LABEL:
        fails.append(f"reuse_evidence_label_mismatch:{role}")
    if reuse.get("fresh") is not False:
        fails.append(f"reuse_evidence_fresh_not_false:{role}")
    if reuse.get("transport") != REUSE_TRANSPORT:
        fails.append(f"reuse_evidence_transport_mismatch:{role}")
    if reuse.get("one_time") is not True:
        fails.append(f"reuse_evidence_not_one_time:{role}")
    for key in ("authorization_id", "authorized_by", "authorized_at", "reused_at"):
        if not isinstance(reuse.get(key), str) or not reuse.get(key, "").strip():
            fails.append(f"reuse_evidence_field_missing:{key}")
    if not _is_hash(reuse.get("authorization_file_sha256")):
        fails.append("reuse_authorization_file_sha_invalid")
    scope = reuse.get("authorization_scope") if isinstance(reuse.get("authorization_scope"), Mapping) else {}
    use_scope = reuse.get("use_scope") if isinstance(reuse.get("use_scope"), Mapping) else {}
    if scope.get("version") != "480":
        fails.append("reuse_scope_version_not_supported")
    allowed_keys = scope.get("allowed_report_keys")
    report_key = str(use_scope.get("report_key") or "")
    if not isinstance(allowed_keys, list) or report_key not in allowed_keys or not report_key:
        fails.append("reuse_use_scope_not_authorized")
    try:
        root_p = pathlib.Path(root).expanduser().resolve()
        try:
            version = (root_p / "VERSION").read_text(encoding="utf-8").strip()
        except OSError:
            version = ""
        if str(scope.get("version") or "") != version:
            fails.append("reuse_version_scope_mismatch")
        auth_at = _parse_ts(reuse.get("authorized_at"))
        vf = _parse_ts(scope.get("valid_from"))
        vu = _parse_ts(scope.get("valid_until"))
        reused_at = _parse_ts(reuse.get("reused_at"))
        if auth_at > vf:
            fails.append("reuse_authorization_window_before_grant")
        if reused_at < vf or reused_at > vu:
            fails.append("reuse_outside_authorization_window")
    except Exception as exc:  # noqa: BLE001
        fails.append(f"reuse_time_invalid:{type(exc).__name__}")
    orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
    orig_sha = str(orig.get("raw_sha256") or "")
    if not _is_hash(orig_sha) or orig_sha != raw_sha:
        fails.append(f"reuse_original_raw_hash_mismatch:{role}")
    if int(orig.get("raw_bytes") or 0) != int(fetch.get("wire_bytes") or 0):
        fails.append(f"reuse_original_raw_bytes_mismatch:{role}")
    if orig.get("http_status") != 200:
        fails.append(f"reuse_original_http_status_mismatch:{role}")
    for key in ("txn_id", "trace_dir", "raw_path", "started_at"):
        if not isinstance(orig.get(key), str) or not orig.get(key, "").strip():
            fails.append(f"reuse_original_field_missing:{key}")
    arch = reuse.get("archive") if isinstance(reuse.get("archive"), Mapping) else {}
    if arch.get("sha256") != raw_sha:
        fails.append(f"reuse_archive_hash_mismatch:{role}")
    if int(arch.get("bytes") or 0) != int(fetch.get("wire_bytes") or 0):
        fails.append(f"reuse_archive_bytes_mismatch:{role}")
    summary.update({
        "authorization_id": reuse.get("authorization_id"),
        "authorized_by": reuse.get("authorized_by"),
        "authorized_at": reuse.get("authorized_at"),
        "use_scope": dict(use_scope),
        "provenance_label": REUSE_LABEL,
        "fresh": False,
        "reused": True,
        "original_txn_id": orig.get("txn_id"),
        "original_trace_dir": orig.get("trace_dir"),
        "original_raw_path": orig.get("raw_path"),
        "original_fetched_at": orig.get("started_at"),
        "http_status_origin": fetch.get("http_status_origin"),
    })

    # 1) 随报告归档的授权副本（自包含、可离线复核）。
    bundle = pathlib.Path(bundle_dir) if bundle_dir is not None else None
    auth_obj: dict[str, Any] = {}
    ap = (bundle / REUSE_AUTH_FILENAME) if bundle is not None else None
    if ap is None or not ap.is_file():
        fails.append(f"reuse_authorization_copy_missing:{role}")
    else:
        try:
            ab = ap.read_bytes()
            if _sha(ab) != str(reuse.get("authorization_file_sha256") or ""):
                fails.append(f"reuse_authorization_copy_hash_mismatch:{role}")
            parsed = json.loads(ab.decode("utf-8"))
            if isinstance(parsed, dict):
                auth_obj = parsed
            else:
                fails.append(f"reuse_authorization_copy_not_object:{role}")
        except Exception as exc:  # noqa: BLE001
            fails.append(f"reuse_authorization_copy_unreadable:{type(exc).__name__}")
    if auth_obj:
        if auth_obj.get("schema") != AUTH_SCHEMA:
            fails.append("reuse_authorization_schema_mismatch")
        if auth_obj.get("one_time") is not True:
            fails.append("reuse_authorization_not_one_time")
        if str(auth_obj.get("authorization_id") or "") != str(reuse.get("authorization_id") or ""):
            fails.append("reuse_authorization_id_mismatch")
        if str(auth_obj.get("authorized_by") or "") != str(reuse.get("authorized_by") or ""):
            fails.append("reuse_authorized_by_mismatch")
        if str(auth_obj.get("authorized_at") or "") != str(reuse.get("authorized_at") or ""):
            fails.append("reuse_authorized_at_mismatch")
        if _canon(auth_obj.get("scope") if isinstance(auth_obj.get("scope"), Mapping) else {}) != _canon(scope):
            fails.append("reuse_authorization_scope_mismatch")
        aentry = next((e for e in (auth_obj.get("sources") or [])
                       if isinstance(e, Mapping) and str(e.get("url") or "") == url), None)
        if aentry is None:
            fails.append("reuse_authorization_source_not_found")
        else:
            compare = [
                ("role", role), ("raw_sha256", raw_sha),
                ("original_txn_id", str(orig.get("txn_id") or "")),
                ("original_trace_rel", str(orig.get("trace_dir") or "").replace("\\", "/")),
                ("original_raw_path", str(orig.get("raw_path") or "")),
                ("original_fetched_at", str(orig.get("started_at") or "")),
                ("raw_bytes", int(orig.get("raw_bytes") or 0)),
            ]
            for key, want in compare:
                got = aentry.get(key)
                if key == "raw_bytes":
                    got = int(got or 0)
                if got != want:
                    fails.append(f"reuse_authorization_source_{key}_mismatch")
    # 2) 当前仓库里的授权文件若存在，必须与采集时冻结的字节完全一致
    #    （不存在则以随报告归档的授权副本为准；删除授权文件可阻止未来新抓取复用）。
    try:
        live_auth = authorization_path(root)
        if live_auth.is_file():
            if _sha(live_auth.read_bytes()) != str(reuse.get("authorization_file_sha256") or ""):
                fails.append(f"reuse_live_authorization_changed:{role}")
        else:
            warns.append(f"reuse_live_authorization_absent_using_bundled_copy:{role}")
    except Exception as exc:  # noqa: BLE001
        fails.append(f"reuse_live_authorization_unreadable:{type(exc).__name__}")
    # 3) 若原始 trace 仍在（live 仓库/非快照），复核历史事务与原始 raw 文件；
    #    快照审计里原始 trace 不随当前归档复制，已有授权副本+raw hash 自包含。
    root_p = pathlib.Path(root).expanduser().resolve()
    rel = str(orig.get("trace_dir") or "").replace("\\", "/")
    td = None
    if rel and not rel.startswith("/") and ":" not in rel and ".." not in rel.split("/"):
        cand = (root_p / rel).resolve()
        try:
            cand.relative_to(root_p)
            if cand.is_dir():
                td = cand
        except ValueError:
            td = None
    if td is None:
        warns.append(f"reuse_original_trace_not_present_in_root:{role}")
        summary["original_trace_verified"] = False
    else:
        try:
            txns = _read_original_transactions(td)
            tid = str(orig.get("txn_id") or "")
            tx = next((t for t in txns if str(t.get("txn_id") or "") == tid), None)
            if tx is None:
                fails.append(f"reuse_original_transaction_missing:{role}")
            else:
                oks = [
                    (str(tx.get("endpoint") or "") == url, "reuse_original_transaction_url_mismatch"),
                    (str(tx.get("raw_path") or "") == str(orig.get("raw_path") or ""), "reuse_original_transaction_raw_path_mismatch"),
                    (str(tx.get("raw_response_sha256") or "") == raw_sha, "reuse_original_transaction_raw_hash_mismatch"),
                    (int(tx.get("raw_response_bytes") or 0) == int(orig.get("raw_bytes") or 0), "reuse_original_transaction_raw_bytes_mismatch"),
                    (tx.get("http_status") == 200, "reuse_original_transaction_http_status_not_200"),
                    (str(tx.get("business_status") or "") in ("ok", "success"), "reuse_original_transaction_business_status_not_ok"),
                    (not str(tx.get("error_type") or ""), "reuse_original_transaction_has_error"),
                    (not bool(tx.get("raw_redacted")), "reuse_original_transaction_raw_redacted"),
                    (str(tx.get("started_at") or tx.get("ts_utc") or "") == str(orig.get("started_at") or ""),
                     "reuse_original_transaction_time_mismatch"),
                ]
                for ok, code in oks:
                    if not ok:
                        fails.append(f"{code}:{role}")
                if str(tx.get("ended_at") or "") != str(orig.get("ended_at") or ""):
                    fails.append(f"reuse_original_transaction_end_time_mismatch:{role}")
                rel_raw = str(orig.get("raw_path") or "")
                if not rel_raw or rel_raw.startswith("/") or ".." in rel_raw.split("/") or "\\" in rel_raw:
                    fails.append(f"reuse_original_raw_path_invalid:{role}")
                else:
                    rp = td.joinpath(*rel_raw.split("/"))
                    try:
                        rp.resolve().relative_to(td)
                    except ValueError:
                        rp = None
                    if rp is None or not rp.is_file():
                        fails.append(f"reuse_original_raw_file_missing:{role}")
                    else:
                        rb = rp.read_bytes()
                        if _sha(rb) != raw_sha or len(rb) != int(orig.get("raw_bytes") or 0):
                            fails.append(f"reuse_original_raw_file_hash_mismatch:{role}")
                        else:
                            summary["original_trace_verified"] = True
        except Exception as exc:  # noqa: BLE001
            fails.append(f"reuse_original_trace_check_exception:{type(exc).__name__}")
    return fails, warns, summary


def public_reused_sources(cal_report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """供 P1a ledger / audit 展示的复用来源摘要（确定性，可由报告重算）。"""
    out: list[dict[str, Any]] = []
    for s in (cal_report.get("sources") if isinstance(cal_report, Mapping) else []) or []:
        if not isinstance(s, Mapping):
            continue
        fetch = s.get("fetch") if isinstance(s.get("fetch"), Mapping) else {}
        if fetch.get("reused") is not True:
            continue
        reuse = fetch.get("reuse") if isinstance(fetch.get("reuse"), Mapping) else {}
        orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
        out.append({
            "role": str(s.get("role") or ""),
            "url": str(s.get("url") or ""),
            "raw_sha256": str(fetch.get("raw_sha256") or ""),
            "http_status": fetch.get("http_status"),
            "reused": True,
            "fresh": False,
            "provenance_label": REUSE_LABEL,
            "authorization_id": reuse.get("authorization_id"),
            "authorized_by": reuse.get("authorized_by"),
            "authorized_at": reuse.get("authorized_at"),
            "authorization_file_sha256": reuse.get("authorization_file_sha256"),
            "use_scope": dict(reuse.get("use_scope") or {}) if isinstance(reuse.get("use_scope"), Mapping) else {},
            "reused_at": reuse.get("reused_at"),
            "original_txn_id": orig.get("txn_id"),
            "original_trace_dir": orig.get("trace_dir"),
            "original_raw_path": orig.get("raw_path"),
            "original_fetched_at": orig.get("started_at"),
            "fresh_http_in_this_run": False,
        })
    return out


def reused_calendar_receipts(root: Any, out_dir: Any, trace_dir: Any, cal_report: Mapping[str, Any], *,
                             day: str, parser_version: str = "") -> list[dict[str, Any]]:
    """为被授权的历史复用来源生成带明确标记的 P1a receipt（不是新 HTTP 成功）。"""
    import p1a_raw_receipts as PR  # 延迟导入，避免与 raw 回执模块循环依赖

    root_p = pathlib.Path(root).resolve()
    out_p = pathlib.Path(out_dir).resolve()
    td = pathlib.Path(trace_dir).resolve()
    bundle = out_p / "calendar_sources"
    receipts: list[dict[str, Any]] = []
    iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    for src in (cal_report.get("sources") if isinstance(cal_report, Mapping) else []) or []:
        if not isinstance(src, Mapping):
            continue
        fetch = src.get("fetch") if isinstance(src.get("fetch"), Mapping) else {}
        if fetch.get("reused") is not True:
            continue
        role = str(src.get("role") or "")
        url = str(src.get("url") or "")
        raw_sha = str(fetch.get("raw_sha256") or "")
        rf = src.get("raw_file") if isinstance(src.get("raw_file"), Mapping) else {}
        name = str(rf.get("name") or "")
        rp = bundle / "raw" / name if name else None
        if rp is None or not rp.is_file():
            raise ValueError(f"reused_source_archive_missing:{role}")
        raw = rp.read_bytes()
        if _sha(raw) != raw_sha:
            raise ValueError(f"reused_source_archive_hash_mismatch:{role}")
        fails, _warns, _sum = verify_reuse_source(src, bundle_dir=bundle, root=root_p)
        if fails:
            raise ValueError(f"reused_source_not_verified:{role}:{','.join(fails[:4])}")
        reuse = dict(fetch.get("reuse") or {})
        orig = dict(reuse.get("original_fetch") or {})
        safe_role = "".join(c if c.isalnum() or c in "._-" else "_" for c in role)
        reuse_name = f"reuse-{safe_role}-{raw_sha[:16]}.bin"
        rawdir = td / "raw"
        rawdir.mkdir(parents=True, exist_ok=True)
        target = rawdir / reuse_name
        if not target.is_file() or _sha(target.read_bytes()) != raw_sha:
            PR._atomic_write(target, raw)
        ledger_rel = f"raw/{reuse_name}"
        reuse["ledger_raw_path"] = ledger_rel
        auth_sha = str(reuse.get("authorization_file_sha256") or "")
        auth_id = str(reuse.get("authorization_id") or "")
        fp = str(orig.get("request_fingerprint_sha256") or "")
        if not PR._is_hash(fp):
            fp = PR._sha_bytes(PR._canonical_bytes({
                "url": url, "raw_sha256": raw_sha, "authorization_id": auth_id,
                "original_txn_id": str(orig.get("txn_id") or ""),
            }))
        receipt: dict[str, Any] = {
            "receipt_id": f"reuse:{auth_id}:{safe_role}:{raw_sha[:16]}",
            "domain": "official_calendar_source",
            "input_key": f"cn:{role}",
            "source": "official_calendar_source_historical_archive_reuse",
            "endpoint": url,
            "method": REUSE_METHOD,
            "request_fingerprint_sha256": fp,
            "request_params_redacted": {
                "payload_redacted": None, "query_redacted": "",
                "transport": REUSE_TRANSPORT, "authorization_id": auth_id,
                "use_scope": dict(reuse.get("use_scope") or {}),
            },
            "as_of": iso, "data_date": iso,
            "fetch_started_at": str(orig.get("started_at") or ""),
            "fetch_ended_at": str(orig.get("ended_at") or orig.get("started_at") or ""),
            # http_status=200 是历史原始抓取的观测值，不是本轮新 HTTP 成功：
            # evidence_grade/reused/fresh/provenance_label/http_status_origin 明确区分。
            "http_status": 200,
            "business_status": "ok",
            "attempt_index": 1, "is_retry": False,
            "rate_limit_headers": {}, "pagination_complete": True,
            "parser_version": str(parser_version or cal_report.get("parser_version") or "calendar-provenance/1"),
            "unit_currency": "",
            "raw_response_sha256": raw_sha,
            "raw_response_bytes": len(raw),
            "raw_stored_sha256": raw_sha,
            "raw_redacted": False,
            "raw_response_path": ledger_rel,
            "canonical_payload_sha256": raw_sha,
            "canonicalization_version": PR.CANON_VERSION,
            "evidence_grade": REUSE_EVIDENCE_GRADE,
            "area": "cn", "success": True, "is_retry_attempt": False,
            "page": None, "error_type": "",
            "reused": True, "fresh": False,
            "transport": REUSE_TRANSPORT,
            "provenance_label": REUSE_LABEL,
            "http_status_origin": "historical_capture:" + str(orig.get("started_at") or ""),
            "authorization_id": auth_id,
            "authorized_by": reuse.get("authorized_by"),
            "authorized_at": reuse.get("authorized_at"),
            "authorization_file_sha256": auth_sha,
            "reuse_scope": dict(reuse.get("use_scope") or {}),
            "original_txn_id": orig.get("txn_id"),
            "original_trace_dir": orig.get("trace_dir"),
            "original_raw_path": orig.get("raw_path"),
            "original_fetched_at": orig.get("started_at"),
            "reuse": reuse,
        }
        receipts.append(receipt)
    return receipts


def verify_receipt_record(receipt: Mapping[str, Any]) -> list[str]:
    """P1a ledger 校验：复用回执必须具备完整明确的非 fresh 标记与授权字段。"""
    bad: list[str] = []
    rid = str(receipt.get("receipt_id") or "")
    if receipt.get("evidence_grade") != REUSE_EVIDENCE_GRADE:
        bad.append(f"reuse_receipt_grade_mismatch:{rid}")
    if receipt.get("reused") is not True:
        bad.append(f"reuse_receipt_flag_missing:{rid}")
    if receipt.get("fresh") is not False:
        bad.append(f"reuse_receipt_fresh_not_false:{rid}")
    if receipt.get("transport") != REUSE_TRANSPORT or receipt.get("method") != REUSE_METHOD:
        bad.append(f"reuse_receipt_transport_mismatch:{rid}")
    if receipt.get("provenance_label") != REUSE_LABEL:
        bad.append(f"reuse_receipt_label_mismatch:{rid}")
    reuse = receipt.get("reuse") if isinstance(receipt.get("reuse"), Mapping) else {}
    if not reuse:
        return bad + [f"reuse_receipt_evidence_missing:{rid}"]
    if reuse.get("label") != REUSE_LABEL or reuse.get("fresh") is not False \
            or reuse.get("transport") != REUSE_TRANSPORT or reuse.get("one_time") is not True:
        bad.append(f"reuse_receipt_evidence_flags_invalid:{rid}")
    if str(receipt.get("authorization_id") or "") != str(reuse.get("authorization_id") or ""):
        bad.append(f"reuse_receipt_authorization_id_mismatch:{rid}")
    if str(receipt.get("authorized_by") or "") != str(reuse.get("authorized_by") or ""):
        bad.append(f"reuse_receipt_authorized_by_mismatch:{rid}")
    if str(receipt.get("authorized_at") or "") != str(reuse.get("authorized_at") or ""):
        bad.append(f"reuse_receipt_authorized_at_mismatch:{rid}")
    if _canon(receipt.get("reuse_scope") or {}) != _canon(reuse.get("use_scope") or {}):
        bad.append(f"reuse_receipt_scope_mismatch:{rid}")
    orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
    if str(receipt.get("original_txn_id") or "") != str(orig.get("txn_id") or ""):
        bad.append(f"reuse_receipt_original_txn_mismatch:{rid}")
    if str(receipt.get("original_trace_dir") or "") != str(orig.get("trace_dir") or ""):
        bad.append(f"reuse_receipt_original_trace_mismatch:{rid}")
    if str(receipt.get("original_raw_path") or "") != str(orig.get("raw_path") or ""):
        bad.append(f"reuse_receipt_original_raw_path_mismatch:{rid}")
    if str(receipt.get("original_fetched_at") or "") != str(orig.get("started_at") or ""):
        bad.append(f"reuse_receipt_original_fetch_time_mismatch:{rid}")
    if str(receipt.get("raw_response_sha256") or "") != str(orig.get("raw_sha256") or ""):
        bad.append(f"reuse_receipt_raw_hash_mismatch:{rid}")
    if str(receipt.get("raw_response_sha256") or "") != str((reuse.get("archive") or {}).get("sha256") or ""):
        bad.append(f"reuse_receipt_archive_hash_mismatch:{rid}")
    if str(receipt.get("fetch_started_at") or "") != str(orig.get("started_at") or ""):
        bad.append(f"reuse_receipt_fetch_started_at_not_original:{rid}")
    if not _is_hash(receipt.get("authorization_file_sha256")):
        bad.append(f"reuse_receipt_authorization_hash_invalid:{rid}")
    return bad


def mark_consumed(root: Any, report_key: str, report_path: Any, *, seal_path: Any = None) -> bool:
    """成功交付后登记本次授权对 report_key 的消费（一次性）。"""
    root_p = pathlib.Path(root).resolve()
    rp = pathlib.Path(report_path)
    try:
        rep = json.loads(rp.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    reused = public_reused_sources(rep if isinstance(rep, Mapping) else {})
    if not reused:
        return False
    auth_ids = [str(x.get("authorization_id") or "") for x in reused if x.get("authorization_id")]
    if not auth_ids:
        return False
    ledger = _read_consumption(root_p)
    for u in ledger.get("uses") or []:
        if isinstance(u, Mapping) and str(u.get("report_key") or "") == report_key:
            return False
    entry: dict[str, Any] = {
        "report_key": report_key,
        "authorization_id": auth_ids[0],
        "consumed_at": _iso(_now_utc()),
        "report_sha256": _sha(rp.read_bytes()),
    }
    if seal_path is not None:
        sp = pathlib.Path(seal_path)
        if sp.is_file():
            entry["seal_sha256"] = _sha(sp.read_bytes())
    ledger.setdefault("uses", []).append(entry)
    ledger["schema"] = CONSUMPTION_SCHEMA
    _atomic_write(consumption_path(root_p), _canon(ledger) + b"\n")
    return True
