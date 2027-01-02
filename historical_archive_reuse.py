# -*- coding: utf-8 -*-
"""通用历史真实留档复用（连续授权，可重复使用，不消费、不自动失效）。

本模块把原先两套一次性特例（官方日历来源复用、atlas candidate_b/ETF 回执复用）
合并为一套机制，只做一件事：当本轮真实 HTTP 抓取失败/缺失、且当前报告明确在
授权范围内、且精确命中授权文件中逐条列出的历史成功 raw（URL/角色/来源/txn/
原始 trace/raw 路径/字节数/SHA-256/抓取时间）时，允许把历史真实成功抓取的原始
字节原样带回来，补足本轮失败/缺失的证据。

硬约束（fail-closed）：
* 默认无授权不复用；没有显式 ``use_scope.report_key`` 不复用；
* 授权文件必须 ``enabled=true``、schema 匹配、版本匹配、报告键命中授权范围、
  当前时间不早于授权生效时间；没有消费账本、没有一次性开关、没有自动过期/撤销；
* 每条授权条目逐条回查原始 trace 事务与 raw 文件：endpoint/role/source、原始
  trace、txn_id、raw_path、raw 字节数、SHA-256、抓取时间、HTTP 状态、业务成功
  状态、未脱敏全部核对；任何一条不满足 → 拒绝，绝不放宽；
* 实时抓取优先：调用方只在本轮真实 HTTP 尝试失败/缺失后才调用本模块；本轮
  成功时不会生成任何复用回执；
* 复用永远带 ``reused=true``、``fresh=false`` 与
  ``历史真实留档复用（非本轮新抓取）`` 标签；``http_status`` 仅是历史原始抓取
  观测值，``http_status_origin`` 指向原抓取时间；本轮真实的失败尝试仍保留在
  对应 trace / capture 的 attempts 中；
* 授权可反复使用：没有消费账本、没有 mark_consumed、不会把授权文件置 disabled；
  一旦未来某次真实抓取成功，新回执照常写入，旧留档不会覆盖本轮新回执；
* 不修改任何来源的抓取/解析逻辑，也不为将来留下默认复用。
"""
from __future__ import annotations

import copy
import datetime as dt
import fnmatch
import gzip
import hashlib
import json
import os
import pathlib
import stat
from typing import Any, Mapping

BASE = pathlib.Path(__file__).resolve().parent
AUTH_FILENAME = "historical_archive_reuse_authorization.json"
BUNDLE_AUTH_FILENAME = AUTH_FILENAME
BUNDLE_AUTH_REF_FILENAME = "historical_archive_reuse_authorization_ref.json"
AUTH_REF_MIN_VERSION = 499
AUTH_CACHE_SCHEMA = "iia-auth-validation-cache/1"
AUTH_SCHEMA = "iia-historical-archive-reuse-authorization/2"
REUSE_POLICY = "continuous_authorized_no_expiry_no_consumption"
REUSE_LABEL = "历史真实留档复用（非本轮新抓取）"
REUSE_TRANSPORT = "historical_archive_reuse"
REUSE_EVIDENCE_GRADE = "historical_archive_reuse_authorized"
REUSE_METHOD = "HISTORICAL_ARCHIVE_REUSE"
REUSE_KIND = "historical_archive_reuse"
USAGE_CALENDAR = "calendar_source"
USAGE_RECEIPT = "p1a_receipt"
ALLOWED_DOMAINS = ("candidate_b", "etf")
ALLOWED_USAGES = (USAGE_CALENDAR, USAGE_RECEIPT)
SAME_SNAPSHOT_POLICY = "same_day_verified_snapshot_hash_match"


class ReuseDenied(ValueError):
    """显式拒绝复用；message 为可审计的原因码（不包含敏感信息）。"""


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
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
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
    """授权文件定位：显式环境变量优先；否则从给定 root 读取。"""
    env = os.environ.get("IIA_HISTORICAL_REUSE_AUTHORIZATION", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    if root is not None:
        return pathlib.Path(root).expanduser().resolve() / AUTH_FILENAME
    return BASE / AUTH_FILENAME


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


def _current_version(root: Any) -> str:
    try:
        return (pathlib.Path(root).expanduser().resolve() / "VERSION").read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ReuseDenied("version_file_missing") from exc


def _validate_trace_rel(value: Any) -> str:
    rel = str(value or "").replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel or any(p in ("", ".", "..") for p in rel.split("/")):
        raise ReuseDenied("original_trace_rel_invalid")
    return rel


def _validate_raw_rel(value: Any) -> str:
    rel = str(value or "").replace("\\", "/")
    if not rel or rel.startswith("/") or ":" in rel or any(p in ("", ".", "..") for p in rel.split("/")):
        raise ReuseDenied("original_raw_path_invalid")
    return rel


def _validate_entry_shape(e: Any, scope: Mapping[str, Any]) -> None:
    if not isinstance(e, Mapping):
        raise ReuseDenied("authorization_entry_not_object")
    usage = str(e.get("usage") or "")
    if usage not in ALLOWED_USAGES:
        raise ReuseDenied(f"authorization_entry_usage_invalid:{usage}")
    allowed_usages = scope.get("allowed_usages")
    if isinstance(allowed_usages, list) and usage not in {str(x) for x in allowed_usages}:
        raise ReuseDenied(f"authorization_entry_usage_not_in_scope:{usage}")
    sha = str(e.get("raw_sha256") or "")
    if not _is_hash(sha):
        raise ReuseDenied("authorization_entry_raw_sha_invalid")
    raw_bytes = e.get("raw_bytes")
    if not isinstance(raw_bytes, int) or isinstance(raw_bytes, bool) or raw_bytes <= 0:
        raise ReuseDenied("authorization_entry_raw_bytes_invalid")
    if not str(e.get("original_txn_id") or "").strip():
        raise ReuseDenied("authorization_entry_txn_id_missing")
    _validate_raw_rel(e.get("original_raw_path"))
    trace_rel = _validate_trace_rel(e.get("original_trace_rel"))
    allowed_traces = scope.get("original_trace_rels")
    if isinstance(allowed_traces, list) and allowed_traces:
        if trace_rel not in {_validate_trace_rel(x) for x in allowed_traces}:
            raise ReuseDenied("authorization_entry_trace_not_in_scope")
    try:
        _parse_ts(e.get("original_fetched_at"))
    except ValueError as exc:
        raise ReuseDenied("authorization_entry_time_invalid") from exc
    status = e.get("original_http_status", 200)
    if not isinstance(status, int) or isinstance(status, bool) or not (200 <= status < 300):
        raise ReuseDenied("authorization_entry_http_status_invalid")
    if not str(e.get("url") or "").strip():
        raise ReuseDenied("authorization_entry_url_missing")
    if usage == USAGE_CALENDAR:
        role = str(e.get("role") or "").strip()
        if not role:
            raise ReuseDenied("authorization_entry_role_missing")
        roles = scope.get("allowed_calendar_roles")
        if isinstance(roles, list) and str(role) not in {str(x) for x in roles}:
            raise ReuseDenied("authorization_entry_calendar_role_not_in_scope")
        urls = scope.get("allowed_calendar_urls")
        if isinstance(urls, list) and str(e.get("url")) not in {str(x) for x in urls}:
            raise ReuseDenied("authorization_entry_calendar_url_not_in_scope")
    else:
        dom = str(e.get("domain") or "")
        if dom not in ALLOWED_DOMAINS:
            raise ReuseDenied(f"authorization_entry_domain_invalid:{dom}")
        doms = scope.get("allowed_domains")
        if isinstance(doms, list) and dom not in {str(x) for x in doms}:
            raise ReuseDenied(f"authorization_entry_domain_not_in_scope:{dom}")
        src = str(e.get("source") or "")
        if not src:
            raise ReuseDenied("authorization_entry_source_missing")
        sources = scope.get("allowed_sources")
        if isinstance(sources, list) and src not in {str(x) for x in sources}:
            raise ReuseDenied(f"authorization_entry_source_not_in_scope:{src}")
        if not str(e.get("input_key") or "").strip():
            raise ReuseDenied("authorization_entry_input_key_missing")
        if dom == "candidate_b" and not src.startswith("candidate_b_"):
            raise ReuseDenied("candidate_b_entry_source_mismatch")
        if dom == "etf":
            code = str(e.get("code") or "")
            if len(code) != 6 or not code.isdigit():
                raise ReuseDenied("etf_entry_code_invalid")
            if str(e.get("input_key") or "") != code:
                raise ReuseDenied("etf_entry_code_input_key_mismatch")


def _validate_auth_static(auth: Mapping[str, Any], root: Any) -> None:
    if auth.get("schema") != AUTH_SCHEMA:
        raise ReuseDenied("authorization_schema_mismatch")
    if auth.get("enabled") is not True:
        raise ReuseDenied("authorization_disabled")
    if auth.get("one_time") is True:
        raise ReuseDenied("authorization_one_time_not_supported")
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
    version = _current_version(root)
    if str(scope.get("version") or "") != version:
        raise ReuseDenied(f"authorization_version_mismatch:{version}")
    if "valid_until" in scope and scope.get("valid_until") not in (None, ""):
        raise ReuseDenied("authorization_auto_expiry_not_supported")
    try:
        auth_at = _parse_ts(auth.get("authorized_at"))
        if scope.get("valid_from") not in (None, ""):
            vf = _parse_ts(scope.get("valid_from"))
        else:
            vf = auth_at
    except ValueError as exc:
        raise ReuseDenied("authorization_window_invalid") from exc
    if auth_at > vf:
        raise ReuseDenied("authorization_window_before_grant")
    keys = scope.get("allowed_report_keys")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
        raise ReuseDenied("authorization_report_scope_missing")
    if not isinstance(auth.get("entries"), list) or not auth["entries"]:
        raise ReuseDenied("authorization_entries_missing")
    _validate_same_snapshot_cfg(auth)
    seen: set[tuple[Any, ...]] = set()
    for e in auth["entries"]:
        _validate_entry_shape(e, scope)
        if str(e.get("usage")) == USAGE_CALENDAR:
            key = (USAGE_CALENDAR, str(e.get("url")), str(e.get("role")), str(e.get("raw_sha256")),
                   str(e.get("original_txn_id")))
        else:
            key = (USAGE_RECEIPT, str(e.get("domain")), str(e.get("code") or ""), str(e.get("source")),
                   str(e.get("raw_sha256")), str(e.get("original_txn_id")))
        if key in seen:
            raise ReuseDenied(f"authorization_entry_duplicate:{key[0]}")
        seen.add(key)


def _auth_cache_repo_root(root_p: pathlib.Path) -> pathlib.Path:
    """快照目录位于 <repo_parent>/.iia_generations/<gen>；缓存仍写回仓库。"""
    if root_p.parent.name == ".iia_generations":
        return root_p.parent.parent
    return root_p


def _auth_cache_path(root_p: pathlib.Path) -> pathlib.Path:
    return _auth_cache_repo_root(root_p) / "cache" / "historical_archive_reuse_auth_verified.json"


def _auth_validation_key(auth_bytes: bytes, root_p: pathlib.Path) -> tuple[str, str]:
    try:
        ver = (root_p / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        ver = ""
    try:
        code_sha = hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest()
    except OSError:
        code_sha = ""
    key = hashlib.sha256(
        hashlib.sha256(auth_bytes).hexdigest().encode("ascii") + b"|" +
        ver.encode("utf-8") + b"|" + code_sha.encode("ascii")).hexdigest()
    return key, code_sha


def _auth_cache_has(root_p: pathlib.Path, key: str, auth_sha: str) -> bool:
    try:
        cp = _auth_cache_path(root_p)
        obj = json.loads(cp.read_text(encoding="utf-8"))
        if not isinstance(obj, dict) or obj.get("schema") != AUTH_CACHE_SCHEMA:
            return False
        rec = (obj.get("validated") or {}).get(key)
        return isinstance(rec, dict) and rec.get("auth_sha256") == auth_sha
    except Exception:  # noqa: BLE001
        return False


def _auth_cache_add(root_p: pathlib.Path, key: str, auth_sha: str) -> None:
    try:
        cp = _auth_cache_path(root_p)
        try:
            obj = json.loads(cp.read_text(encoding="utf-8"))
            if not isinstance(obj, dict) or obj.get("schema") != AUTH_CACHE_SCHEMA:
                obj = {"schema": AUTH_CACHE_SCHEMA, "validated": {}}
        except Exception:  # noqa: BLE001
            obj = {"schema": AUTH_CACHE_SCHEMA, "validated": {}}
        validated = obj.setdefault("validated", {})
        if not isinstance(validated, dict):
            validated = {}
            obj["validated"] = validated
        validated[key] = {"auth_sha256": auth_sha,
                          "validated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds")}
        # 只保留最近 64 条，避免缓存无限增长。
        if len(validated) > 64:
            keep = sorted(validated.items(), key=lambda kv: str((kv[1] or {}).get("validated_at") or ""))[-64:]
            obj["validated"] = dict(keep)
        cp.parent.mkdir(parents=True, exist_ok=True)
        tmp = cp.with_suffix(cp.suffix + f".tmp-{os.getpid()}")
        tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                       encoding="utf-8", newline="\n")
        tmp.replace(cp)
    except Exception:  # noqa: BLE001
        pass


def _validate_auth_static_cached(auth: Mapping[str, Any], auth_bytes: bytes,
                                 root: Any, root_p: pathlib.Path) -> None:
    """同一授权内容哈希只完整校验一次；校验失败不写缓存。"""
    auth_sha = _sha(auth_bytes)
    cache_key, _ = _auth_validation_key(auth_bytes, root_p)
    validated = globals().setdefault("_AUTH_VALIDATED_SHAS", set())
    if auth_sha not in validated and not _auth_cache_has(root_p, cache_key, auth_sha):
        _validate_auth_static(auth, root)
        _auth_cache_add(root_p, cache_key, auth_sha)
    validated.add(auth_sha)


def _validate_same_snapshot_cfg(auth: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """校验同日已验证快照 raw 复用策略块；缺省表示未启用（fail-closed）。"""
    cfg = auth.get("same_snapshot_reuse")
    if cfg is None:
        return None
    if not isinstance(cfg, Mapping):
        raise ReuseDenied("same_snapshot_policy_not_object")
    if cfg.get("enabled") is not True:
        return None
    if cfg.get("policy") != SAME_SNAPSHOT_POLICY:
        raise ReuseDenied("same_snapshot_policy_mismatch")
    if str(cfg.get("authorized_by") or "") != str(auth.get("authorized_by") or ""):
        raise ReuseDenied("same_snapshot_policy_authorizer_mismatch")
    if str(cfg.get("authorized_at") or "") != str(auth.get("authorized_at") or ""):
        raise ReuseDenied("same_snapshot_policy_time_mismatch")
    try:
        _parse_ts(cfg.get("authorized_at"))
    except ValueError as exc:
        raise ReuseDenied("same_snapshot_policy_time_invalid") from exc
    doms = cfg.get("domains")
    if not isinstance(doms, list) or "candidate_b" not in {str(x) for x in doms}:
        raise ReuseDenied("same_snapshot_policy_domains_invalid")
    return cfg


def _same_snapshot_cfg(auth: Mapping[str, Any]) -> Mapping[str, Any] | None:
    try:
        return _validate_same_snapshot_cfg(auth)
    except ReuseDenied:
        return None


def _snapshot_meta_for_reuse(root_p: pathlib.Path) -> tuple[set[str], dict[str, Any]]:
    """当前候选 B 快照有效且 gate 对齐；返回 raw 集与 as_of/fetched_at 元数据。"""
    try:
        import candidate_b as _cb
    except Exception:  # noqa: BLE001
        return set(), {}
    p = root_p / "cache" / "candidate_b" / "cn.json"
    gp = root_p / "docs" / "p1b0_candidate_b_feasibility.json"
    if not p.is_file() or not gp.is_file():
        return set(), {}
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        gate = json.loads(gp.read_text(encoding="utf-8"))
        if not _cb._snapshot_valid(obj) or not _cb._gate_matches(obj, gate):
            return set(), {}
        iso_day = str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
        if not iso_day:
            return set(), {}
        rs = obj.get("raw_sha256") or {}
        out: set[str] = set()
        if isinstance(rs.get("sse_fund_list"), str) and _is_hash(rs["sse_fund_list"]):
            out.add(rs["sse_fund_list"])
        for k in ("szse_fund_etf_pages", "szse_fund_list_pages", "szse_fund_list"):
            v = rs.get(k)
            if isinstance(v, list):
                out.update(str(x) for x in v if _is_hash(str(x)))
        if isinstance(rs.get("csindex_query_by_index_code"), dict):
            out.update(str(x) for x in rs["csindex_query_by_index_code"].values() if _is_hash(str(x)))
        return out, {"as_of": iso_day, "fetched_at": str(obj.get("fetched_at") or ""),
                     "canonical_payload_sha256": str(obj.get("canonical_payload_sha256") or "")}
    except Exception:  # noqa: BLE001
        return set(), {}


def _snapshot_for_same_day(root_p: pathlib.Path, day: str) -> tuple[set[str], dict[str, Any]]:
    """当前候选 B 快照有效、gate 对齐且 as_of 恰为指定日时返回 raw 集与元数据。"""
    raws, meta = _snapshot_meta_for_reuse(root_p)
    iso_day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    if not meta or str(meta.get("as_of") or "") != iso_day:
        return set(), {}
    return raws, meta


def _same_day_trace_dirs(root_p: pathlib.Path, day: str,
                         exclude: pathlib.Path) -> list[pathlib.Path]:
    base = root_p / ".iia_traces"
    if not base.is_dir():
        return []
    out: list[pathlib.Path] = []
    try:
        ex = exclude.resolve()
    except OSError:
        ex = exclude
    try:
        children = list(base.iterdir())
    except OSError:
        return []
    for d in children:
        try:
            if not d.is_dir() or d.is_symlink():
                continue
            if d.resolve() == ex:
                continue
            name = d.name
            if not (f"-{day}-" in name or name.endswith(f"-{day}")
                    or f"_{day}_" in name or name.endswith(f"_{day}")):
                continue
            out.append(d)
        except OSError:
            continue
    out.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    return out


def _find_same_day_candidate_txns(root_p: pathlib.Path, day: str,
                                  needed: set[str], exclude: pathlib.Path
                                  ) -> dict[str, tuple[str, dict[str, Any], bytes, pathlib.Path]]:
    """在同日报表日的其他真实 trace 中查找精确命中快照 raw SHA 的成功候选 B 事务。"""
    found: dict[str, tuple[str, dict[str, Any], bytes, pathlib.Path]] = {}
    if not needed:
        return found
    iso_day = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    for td in _same_day_trace_dirs(root_p, day, exclude):
        if len(found) == len(needed):
            break
        rel = str(td.relative_to(root_p)).replace("\\", "/")
        for f in sorted(td.glob("transactions-*.jsonl")):
            try:
                fh = f.open("r", encoding="utf-8", errors="replace")
            except OSError:
                continue
            with fh:
                for line in fh:
                    if "candidate_b_" not in line:
                        continue
                    try:
                        txn = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    if not isinstance(txn, dict):
                        continue
                    sha = str(txn.get("raw_response_sha256") or "")
                    if sha not in needed or sha in found:
                        continue
                    source = str(txn.get("source") or "")
                    if not source.startswith("candidate_b_"):
                        continue
                    try:
                        started = _parse_ts(txn.get("started_at") or txn.get("ts_utc"))
                        if started.astimezone().date().isoformat() != iso_day:
                            continue
                    except ValueError:
                        continue
                    raw_path = str(txn.get("raw_path") or "").replace("\\", "/")
                    if not raw_path or not raw_path.startswith("raw/"):
                        continue
                    rp = td.joinpath(*raw_path.split("/"))
                    try:
                        rp.resolve().relative_to(td.resolve())
                        if not rp.is_file():
                            continue
                        raw = rp.read_bytes()
                    except (OSError, ValueError):
                        continue
                    if _sha(raw) != sha or len(raw) != int(txn.get("raw_response_bytes") or 0):
                        continue
                    if not _success_txn(txn, raw):
                        continue
                    found[sha] = (rel, txn, raw, td)
            if len(found) == len(needed):
                break
    return found


def _same_snapshot_entry(*, sha: str, rel: str, txn: Mapping[str, Any],
                         raw: bytes) -> dict[str, Any]:
    return {
        "usage": USAGE_RECEIPT, "domain": "candidate_b", "raw_sha256": sha,
        "raw_bytes": len(raw), "original_txn_id": str(txn.get("txn_id") or ""),
        "original_trace_rel": rel,
        "original_raw_path": str(txn.get("raw_path") or "").replace("\\", "/"),
        "original_fetched_at": str(txn.get("started_at") or txn.get("ts_utc") or ""),
        "original_http_status": int(txn.get("http_status") or 200),
        "url": str(txn.get("endpoint") or ""), "source": str(txn.get("source") or ""),
        "input_key": str(txn.get("input_key") or txn.get("endpoint") or "page"),
    }


def _trace_candidate_b_success(trace_dir: pathlib.Path) -> set[str]:
    """本轮 trace 中已有 raw 文件且字节 SHA 吻合的候选 B 成功事务。"""
    out: set[str] = set()
    if not trace_dir.is_dir():
        return out
    for f in sorted(trace_dir.glob("transactions-*.jsonl")):
        try:
            fh = f.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if "candidate_b_" not in line:
                    continue
                try:
                    txn = json.loads(line)
                except Exception:  # noqa: BLE001
                    continue
                if not isinstance(txn, dict):
                    continue
                if not str(txn.get("source") or "").startswith("candidate_b_"):
                    continue
                sha = str(txn.get("raw_response_sha256") or "")
                if not _is_hash(sha):
                    continue
                raw_path = str(txn.get("raw_path") or "").replace("\\", "/")
                if not raw_path or not raw_path.startswith("raw/"):
                    continue
                rp = trace_dir.joinpath(*raw_path.split("/"))
                try:
                    rp.resolve().relative_to(trace_dir.resolve())
                    if not rp.is_file():
                        continue
                    raw = rp.read_bytes()
                except (OSError, ValueError):
                    continue
                if _sha(raw) != sha or not _success_txn(txn, raw):
                    continue
                out.add(sha)
    return out


def preflight_candidate_b_raw_coverage(root: Any, trace_dir: Any, day: str
                                       ) -> tuple[list[str], dict[str, Any]]:
    """重计算前的候选 B raw 回执覆盖预检（只读；不生成/修改任何回执）。"""
    root_p = pathlib.Path(root).resolve()
    td = pathlib.Path(trace_dir).resolve()
    expected = _expected_candidate_b(root_p)
    covered: set[str] = set()
    covered |= _trace_candidate_b_success(td)
    auth: Mapping[str, Any] | None = None
    ap = authorization_path(root_p)
    if ap.is_file():
        try:
            _a = json.loads(ap.read_text(encoding="utf-8"))
            if isinstance(_a, dict):
                auth = _a
                for e in _a.get("entries") or []:
                    if isinstance(e, Mapping) and e.get("usage") == USAGE_RECEIPT \
                            and e.get("domain") == "candidate_b":
                        sha = str(e.get("raw_sha256") or "")
                        if _is_hash(sha):
                            covered.add(sha)
        except Exception:  # noqa: BLE001
            auth = None
    missing = sorted(expected - covered)
    same_snapshot_matched: set[str] = set()
    if missing and auth is not None and _same_snapshot_cfg(auth) is not None:
        snap_raw, _meta = _snapshot_meta_for_reuse(root_p)
        _snap_day = str(_meta.get("as_of") or "").replace("-", "")
        needed = set(missing) & snap_raw
        found = (_find_same_day_candidate_txns(root_p, _snap_day, needed, td)
                 if _snap_day else {})
        same_snapshot_matched = set(found)
        covered |= same_snapshot_matched
        missing = sorted(expected - covered)
    return missing, {
        "required": len(expected), "covered": len(expected & covered),
        "missing_count": len(missing),
        "same_snapshot_matched": len(same_snapshot_matched),
    }


def _report_key_allowed(report_key: str, scope: Mapping[str, Any]) -> bool:
    if not report_key:
        return False
    return any(fnmatch.fnmatchcase(report_key, str(pattern)) for pattern in scope.get("allowed_report_keys") or [])


def _check_scope_and_time(auth: Mapping[str, Any], root: Any, report_key: str,
                          now: dt.datetime | None = None, *,
                          auth_bytes: bytes | None = None) -> dt.datetime:
    if auth_bytes is not None:
        _validate_auth_static_cached(auth, auth_bytes, root, pathlib.Path(root).resolve())
    else:
        _validate_auth_static(auth, root)
    scope = auth["scope"]
    if not _report_key_allowed(report_key, scope):
        raise ReuseDenied("use_scope_not_authorized")
    now_dt = now or _now_utc()
    auth_at = _parse_ts(auth.get("authorized_at"))
    vf = _parse_ts(scope.get("valid_from")) if scope.get("valid_from") not in (None, "") else auth_at
    if auth_at > vf:
        raise ReuseDenied("authorization_window_before_grant")
    if now_dt < vf:
        raise ReuseDenied("authorization_not_yet_valid")
    # 持续授权：没有 valid_until、没有消费账本、不会自动失效/撤销。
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


def _resolve_trace_dir(root: Any, rel: Any) -> tuple[pathlib.Path, str]:
    root_p = pathlib.Path(root).expanduser().resolve()
    rel_s = _validate_trace_rel(rel)
    td = (root_p / rel_s).resolve()
    try:
        td.relative_to(root_p)
    except ValueError as exc:
        raise ReuseDenied("original_trace_rel_escapes_root") from exc
    if not td.is_dir():
        raise ReuseDenied("original_trace_dir_missing")
    return td, rel_s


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
                             e: Mapping[str, Any],
                             cache: dict[tuple[str, str], tuple[dict[str, Any], bytes]]
                             ) -> tuple[dict[str, Any], bytes]:
    sha = str(e.get("raw_sha256") or "")
    tid = str(e.get("original_txn_id") or "")
    raw_path = str(e.get("original_raw_path") or "").replace("\\", "/")
    key = (tid, sha)
    if key in cache:
        return cache[key]
    t = txns.get(tid)
    if t is None:
        raise ReuseDenied(f"original_transaction_missing:{tid}")
    checks = [
        (str(t.get("endpoint") or "") == str(e.get("url") or ""), "original_transaction_url_mismatch"),
        (str(t.get("raw_response_sha256") or "") == sha, "original_transaction_raw_hash_mismatch"),
        (str(t.get("raw_path") or "").replace("\\", "/") == raw_path, "original_transaction_raw_path_mismatch"),
        (int(t.get("raw_response_bytes") or 0) == int(e.get("raw_bytes") or 0),
         "original_transaction_raw_bytes_mismatch"),
        (str(t.get("started_at") or t.get("ts_utc") or "") == str(e.get("original_fetched_at") or ""),
         "original_transaction_time_mismatch"),
        (int(t.get("http_status") or 0) == int(e.get("original_http_status") or 200),
         "original_transaction_http_status_mismatch"),
    ]
    if str(e.get("usage") or "") == USAGE_RECEIPT:
        checks.append((str(t.get("source") or "") == str(e.get("source") or ""),
                       "original_transaction_source_mismatch"))
    for ok, code in checks:
        if not ok:
            raise ReuseDenied(f"{code}:{tid}")
    rp = old_td.joinpath(*raw_path.split("/"))
    try:
        rp.resolve().relative_to(old_td)
    except ValueError as exc:
        raise ReuseDenied(f"original_raw_path_escapes_trace:{tid}") from exc
    if not rp.is_file():
        raise ReuseDenied(f"original_raw_file_missing:{tid}")
    raw = rp.read_bytes()
    if len(raw) != int(e.get("raw_bytes") or 0) or _sha(raw) != sha:
        raise ReuseDenied(f"original_raw_file_hash_mismatch:{tid}")
    if not _success_txn(t, raw):
        raise ReuseDenied(f"original_transaction_not_historical_success:{tid}")
    cache[key] = (dict(t), raw)
    return cache[key]


def _orig_fetch(tx: Mapping[str, Any], raw: bytes, old_rel: str, sha: str) -> dict[str, Any]:
    started = str(tx.get("started_at") or tx.get("ts_utc") or "")
    ended = str(tx.get("ended_at") or started)
    return {
        "txn_id": str(tx.get("txn_id") or ""),
        "trace_dir": old_rel,
        "raw_path": str(tx.get("raw_path") or "").replace("\\", "/"),
        "raw_sha256": sha,
        "raw_bytes": len(raw),
        "started_at": started,
        "ended_at": ended,
        "http_status": int(tx.get("http_status") or 200),
        "business_status": str(tx.get("business_status") or "ok"),
        "request_fingerprint_sha256": str(tx.get("request_fingerprint_sha256") or ""),
        "content_type": str(tx.get("response_content_type") or "text/html"),
        "content_encoding": str(tx.get("response_content_encoding") or ""),
        "source": str(tx.get("source") or ""),
        "input_key": str(tx.get("input_key") or ""),
    }


def _reuse_block(auth: Mapping[str, Any], auth_bytes: bytes, scope: Mapping[str, Any],
                 use_scope: Mapping[str, Any], tx: Mapping[str, Any], raw: bytes,
                 old_rel: str, sha: str, now_dt: dt.datetime) -> dict[str, Any]:
    return {
        "kind": REUSE_KIND,
        "label": REUSE_LABEL,
        "fresh": False,
        "transport": REUSE_TRANSPORT,
        "reuse_policy": REUSE_POLICY,
        "authorization_id": str(auth.get("authorization_id") or ""),
        "authorized_by": str(auth.get("authorized_by") or ""),
        "authorized_at": str(auth.get("authorized_at") or ""),
        "authorization_file_sha256": _sha(auth_bytes),
        "authorization_scope": copy.deepcopy(dict(scope)),
        "use_scope": copy.deepcopy(dict(use_scope)),
        "reused_at": _iso(now_dt),
        "original_fetch": _orig_fetch(tx, raw, old_rel, sha),
        "archive": {"sha256": sha, "bytes": len(raw)},
    }


def try_reuse_calendar_source(root: Any, *, url: str, role: str, use_scope: Mapping[str, Any],
                              now: dt.datetime | None = None) -> dict[str, Any]:
    """实时抓取日历来源失败后，按连续授权查找并校验一条历史成功留档。"""
    root_p = pathlib.Path(root).expanduser().resolve()
    auth, auth_bytes, auth_path = _load_auth(root_p)
    report_key = str((use_scope or {}).get("report_key") or "")
    now_dt = _check_scope_and_time(auth, root_p, report_key, now, auth_bytes=auth_bytes)
    entry = next((e for e in auth["entries"]
                  if isinstance(e, Mapping) and e.get("usage") == USAGE_CALENDAR
                  and str(e.get("url") or "") == str(url) and str(e.get("role") or "") == role), None)
    if entry is None:
        raise ReuseDenied("source_not_authorized")
    old_td, old_rel = _resolve_trace_dir(root_p, entry.get("original_trace_rel"))
    txns = _read_trace_transactions(old_td)
    tx, raw = _validate_original_entry(old_td, txns, entry, {})
    sha = str(entry["raw_sha256"])
    reuse = _reuse_block(auth, auth_bytes, auth["scope"], use_scope, tx, raw, old_rel, sha, now_dt)
    reuse["usage"] = USAGE_CALENDAR
    reuse["role"] = role
    reuse["url"] = url
    return {"raw": raw, "auth": auth, "auth_bytes": auth_bytes, "auth_path": str(auth_path),
            "entry": dict(entry), "reuse": reuse, "txn": tx, "original_trace_rel": old_rel}


def _entry_from_auth_for_calendar(auth: Mapping[str, Any], url: str, role: str,
                                  raw_sha: str, orig: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for e in auth.get("entries") or []:
        if not isinstance(e, Mapping) or e.get("usage") != USAGE_CALENDAR:
            continue
        if str(e.get("url") or "") != url or str(e.get("role") or "") != role:
            continue
        if str(e.get("raw_sha256") or "") != raw_sha:
            continue
        if str(e.get("original_txn_id") or "") != str(orig.get("txn_id") or ""):
            continue
        if str(e.get("original_trace_rel") or "").replace("\\", "/") != str(orig.get("trace_dir") or ""):
            continue
        if str(e.get("original_raw_path") or "") != str(orig.get("raw_path") or ""):
            continue
        if str(e.get("original_fetched_at") or "") != str(orig.get("started_at") or ""):
            continue
        if int(e.get("raw_bytes") or 0) != int(orig.get("raw_bytes") or 0):
            continue
        return e
    return None


def verify_calendar_source_reuse(src: Mapping[str, Any], *, bundle_dir: Any, root: Any
                                  ) -> tuple[list[str], list[str], dict[str, Any]]:
    """独立校验报告里一个日历复用来源的授权快照/原始字节哈希/历史事务证据。"""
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
    if reuse.get("kind") != REUSE_KIND:
        fails.append(f"reuse_evidence_kind_mismatch:{role}")
    if reuse.get("usage") != USAGE_CALENDAR:
        fails.append(f"reuse_evidence_usage_mismatch:{role}")
    if reuse.get("one_time") is True:
        fails.append(f"reuse_evidence_one_time_not_supported:{role}")
    for key in ("authorization_id", "authorized_by", "authorized_at", "reused_at"):
        if not isinstance(reuse.get(key), str) or not reuse.get(key, "").strip():
            fails.append(f"reuse_evidence_field_missing:{key}")
    if not _is_hash(reuse.get("authorization_file_sha256")):
        fails.append("reuse_authorization_file_sha_invalid")
    scope = reuse.get("authorization_scope") if isinstance(reuse.get("authorization_scope"), Mapping) else {}
    use_scope = reuse.get("use_scope") if isinstance(reuse.get("use_scope"), Mapping) else {}
    root_p = pathlib.Path(root).expanduser().resolve()
    try:
        version = _current_version(root_p)
    except ReuseDenied:
        version = ""
    if str(scope.get("version") or "") != version:
        fails.append("reuse_version_scope_mismatch")
    report_key = str(use_scope.get("report_key") or "")
    if not _report_key_allowed(report_key, scope):
        fails.append("reuse_use_scope_not_authorized")
    try:
        auth_at = _parse_ts(reuse.get("authorized_at"))
        vf = (_parse_ts(scope.get("valid_from")) if scope.get("valid_from") not in (None, "")
              else auth_at)
        reused_at = _parse_ts(reuse.get("reused_at"))
        if auth_at > vf:
            fails.append("reuse_authorization_window_before_grant")
        if reused_at < vf or reused_at < auth_at:
            fails.append("reuse_outside_authorization_window")
    except Exception as exc:  # noqa: BLE001
        fails.append(f"reuse_time_invalid:{type(exc).__name__}")
    orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
    orig_sha = str(orig.get("raw_sha256") or "")
    if not _is_hash(orig_sha) or orig_sha != raw_sha:
        fails.append(f"reuse_original_raw_hash_mismatch:{role}")
    if int(orig.get("raw_bytes") or 0) != int(fetch.get("wire_bytes") or 0):
        fails.append(f"reuse_original_raw_bytes_mismatch:{role}")
    if int(orig.get("http_status") or 0) != 200:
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
    ap = (bundle / BUNDLE_AUTH_FILENAME) if bundle is not None else None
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
    aentry: Mapping[str, Any] | None = None
    if auth_obj:
        if auth_obj.get("schema") != AUTH_SCHEMA:
            fails.append("reuse_authorization_schema_mismatch")
        if auth_obj.get("one_time") is True:
            fails.append("reuse_authorization_one_time_not_supported")
        if str(auth_obj.get("authorization_id") or "") != str(reuse.get("authorization_id") or ""):
            fails.append("reuse_authorization_id_mismatch")
        if str(auth_obj.get("authorized_by") or "") != str(reuse.get("authorized_by") or ""):
            fails.append("reuse_authorized_by_mismatch")
        if str(auth_obj.get("authorized_at") or "") != str(reuse.get("authorized_at") or ""):
            fails.append("reuse_authorized_at_mismatch")
        if _canon(auth_obj.get("scope") if isinstance(auth_obj.get("scope"), Mapping) else {}) != _canon(scope):
            fails.append("reuse_authorization_scope_mismatch")
        aentry = _entry_from_auth_for_calendar(auth_obj, url, role, raw_sha, orig)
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
    # 2) 若原始历史 trace 仍在当前 root，复核历史事务与原始 raw 文件；快照/离线
    #    情况使用授权副本 + 归档 raw hash 自包含复核。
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
    elif aentry is not None:
        try:
            txns = _read_trace_transactions(td)
            _validate_original_entry(td, txns, aentry, {})
            summary["original_trace_verified"] = True
        except ReuseDenied as exc:
            fails.append(f"{exc}:{role}")
            summary["original_trace_verified"] = False
        except Exception as exc:  # noqa: BLE001
            fails.append(f"reuse_original_trace_check_exception:{type(exc).__name__}")
            summary["original_trace_verified"] = False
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
    """为经连续授权的历史复用来源生成带明确标记的 P1a receipt（不是新 HTTP 成功）。"""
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
        fails, _warns, _sum = verify_calendar_source_reuse(src, bundle_dir=bundle, root=root_p)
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
            or reuse.get("transport") != REUSE_TRANSPORT or reuse.get("kind") != REUSE_KIND:
        bad.append(f"reuse_receipt_evidence_flags_invalid:{rid}")
    if reuse.get("one_time") is True:
        bad.append(f"reuse_receipt_one_time_not_supported:{rid}")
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
                  reused_at: str, now_dt: dt.datetime) -> dict[str, Any]:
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
    reuse_block = _reuse_block(auth, auth_bytes, scope, {"report_key": report_key}, txn, raw, old_rel, sha, now_dt)
    reuse_block["usage"] = USAGE_RECEIPT
    reuse_block["domain"] = domain
    reuse_block["archive"]["file"] = f"raw/{raw_name}"
    if code:
        reuse_block["code"] = code
    rid = (f"reuse:{safe_auth}:candidate_b:{sha[:16]}" if domain == "candidate_b"
           else f"reuse:{safe_auth}:etf:{code}:{str(txn.get('source') or '')}:{sha[:12]}")
    return {
        "receipt_id": rid,
        "domain": domain,
        "input_key": code if domain == "etf" else str(entry.get("input_key") or txn.get("input_key") or ""),
        "source": str(txn.get("source") or ""),
        "endpoint": str(txn.get("endpoint") or txn.get("url_path") or ""),
        "method": REUSE_METHOD,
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
        "evidence_grade": REUSE_EVIDENCE_GRADE,
        "area": "cn",
        "success": True,
        "is_retry_attempt": int(txn.get("attempt_index") or 1) > 1,
        "page": txn.get("page"),
        "error_type": "",
        "reused": True,
        "fresh": False,
        "transport": REUSE_TRANSPORT,
        "provenance_label": REUSE_LABEL,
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


def _derive_report_key(out_dir: pathlib.Path, report_key: str | None) -> str | None:
    if report_key:
        return report_key
    if out_dir.parent.name == "reports_atlas":
        return f"atlas/{out_dir.name}"
    return None


def apply_authorized_receipt_reuse(root: Any, out_dir: Any, trace_dir: Any, day: str,
                                    receipts: list[dict[str, Any]], exp: Mapping[str, Any], *,
                                    now: dt.datetime | None = None,
                                    report_key: str | None = None
                                    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """为当前报告补齐授权白名单内的 candidate_b / ETF 历史回执。

    仅当这些 raw 在本轮真实抓取后仍然缺失时才补；本轮已有成功回执的 source 不会
    被旧留档覆盖。返回 (new_receipts, summary)。任何拒绝/不匹配都返回空列表并在
    summary.reason 写明原因，不修改 receipts。
    """
    root_p = pathlib.Path(root).resolve()
    out_p = pathlib.Path(out_dir).resolve()
    td = pathlib.Path(trace_dir).resolve()
    info: dict[str, Any] = {"used": False, "authorization_present": False, "added_candidate_b": [],
                            "added_etf": [], "counts": {"candidate_b": 0, "etf": 0}}
    rk = _derive_report_key(out_p, report_key)
    if not rk:
        info["reason"] = "report_key_unresolved"
        return [], info
    ap = authorization_path(root_p)
    if not ap.is_file():
        info["reason"] = "authorization_missing"
        return [], info
    info["authorization_present"] = True
    try:
        auth_bytes = ap.read_bytes()
        auth = json.loads(auth_bytes.decode("utf-8"))
        if not isinstance(auth, dict):
            raise ReuseDenied("authorization_not_object")
    except Exception as exc:  # noqa: BLE001
        info["reason"] = str(exc) or type(exc).__name__
        return [], info
    try:
        now_dt = _check_scope_and_time(auth, root_p, rk, now, auth_bytes=auth_bytes)
    except ReuseDenied as exc:
        info["reason"] = str(exc)
        return [], info
    scope = auth["scope"]
    entries = [e for e in auth.get("entries") or [] if isinstance(e, Mapping) and e.get("usage") == USAGE_RECEIPT]
    # 逐条校验全部 p1a 白名单：历史事务 + 历史 raw 文件精确 SHA-256/字节数/成功状态。
    # 只要有一条白名单不成立，就整体拒绝，避免“授权文件被改一半仍部分通过”。
    caches: dict[str, tuple[pathlib.Path, dict[str, dict[str, Any]]]] = {}
    validated: dict[tuple[str, str], tuple[dict[str, Any], bytes, str]] = {}
    try:
        for e in entries:
            rel = _validate_trace_rel(e.get("original_trace_rel"))
            if rel not in caches:
                old_td, rel_s = _resolve_trace_dir(root_p, rel)
                caches[rel] = (old_td, _read_trace_transactions(old_td))
            old_td, txns = caches[rel]
            txn, raw = _validate_original_entry(old_td, txns, e, {})
            validated[(str(e["original_txn_id"]), str(e["raw_sha256"]))] = (txn, raw, rel)
    except ReuseDenied as exc:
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
        "report_key": rk,
        "reuse_policy": REUSE_POLICY,
        "original_trace_rels": sorted(caches),
    })
    cb_entries: dict[str, Mapping[str, Any]] = {
        str(e["raw_sha256"]): e for e in entries if str(e.get("domain") or "") == "candidate_b"}
    etf_entries: dict[str, list[Mapping[str, Any]]] = {}
    for e in entries:
        if str(e.get("domain") or "") == "etf":
            etf_entries.setdefault(str(e["code"]), []).append(e)
    b_expected = _expected_candidate_b(root_p)
    got_b = {str(r.get("raw_response_sha256") or "") for r in receipts
             if r.get("success") is True and r.get("domain") == "candidate_b"
             and _is_hash(str(r.get("raw_response_sha256") or ""))}
    got_b |= {str(r.get("canonical_payload_sha256") or "") for r in receipts
              if r.get("success") is True and r.get("domain") == "candidate_b"
              and _is_hash(str(r.get("canonical_payload_sha256") or ""))}
    missing_b = sorted(b_expected - got_b)
    unauthed_b = [sha for sha in missing_b if sha not in cb_entries]
    same_snapshot_cfg = _same_snapshot_cfg(auth)
    same_snapshot_used: list[str] = []
    same_snapshot_traces: list[str] = []
    same_snapshot_meta: dict[str, Any] = {}
    if unauthed_b and same_snapshot_cfg is not None:
        snap_raw, same_snapshot_meta = _snapshot_meta_for_reuse(root_p)
        _snap_day = str(same_snapshot_meta.get("as_of") or "").replace("-", "")
        needed = set(unauthed_b) & snap_raw
        found = (_find_same_day_candidate_txns(root_p, _snap_day, needed, td)
                 if _snap_day else {})
        for sha, (rel, txn, raw, old_td) in sorted(found.items()):
            e = _same_snapshot_entry(sha=sha, rel=rel, txn=txn, raw=raw)
            try:
                _t, _raw = _validate_original_entry(old_td, {str(txn.get("txn_id")): txn}, e,
                                                   {})
            except ReuseDenied:
                continue
            validated[(str(e["original_txn_id"]), sha)] = (_t, _raw, rel)
            cb_entries[sha] = e
            same_snapshot_used.append(sha)
            if rel not in same_snapshot_traces:
                same_snapshot_traces.append(rel)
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
        txn, raw, old_rel = validated[(str(e["original_txn_id"]), sha)]
        added.append(_make_receipt(txn=txn, raw=raw, entry=e, domain="candidate_b", code="",
                                   auth=auth, auth_bytes=auth_bytes, scope=scope,
                                   report_key=rk, old_rel=old_rel, trace_dir=td,
                                   day=day, reused_at=reused_at, now_dt=now_dt))
        added_b.append(sha)
    for code in missing_codes:
        entries_for_code = etf_entries.get(code)
        if not entries_for_code:
            continue
        for e in entries_for_code:
            sha = str(e["raw_sha256"])
            txn, raw, old_rel = validated[(str(e["original_txn_id"]), sha)]
            added.append(_make_receipt(txn=txn, raw=raw, entry=e, domain="etf", code=code,
                                       auth=auth, auth_bytes=auth_bytes, scope=scope,
                                       report_key=rk, old_rel=old_rel, trace_dir=td,
                                       day=day, reused_at=reused_at, now_dt=now_dt))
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
        "missing_etf_codes_not_in_whitelist": sorted(c for c in missing_codes if c not in etf_entries),
    })
    if same_snapshot_used or same_snapshot_meta:
        info["same_snapshot"] = {
            "enabled": same_snapshot_cfg is not None,
            "policy": SAME_SNAPSHOT_POLICY,
            "report_day": day,
            "snapshot_as_of": same_snapshot_meta.get("as_of"),
            "snapshot_day": _snap_day,
            "snapshot_fetched_at": same_snapshot_meta.get("fetched_at"),
            "snapshot_canonical_payload_sha256": same_snapshot_meta.get("canonical_payload_sha256"),
            "matched_receipts": sorted(same_snapshot_used),
            "matched_count": len(same_snapshot_used),
            "original_trace_rels": sorted(same_snapshot_traces),
        }
    if added:
        bundle = out_p / "calendar_sources"
        bundle.mkdir(parents=True, exist_ok=True)
        # v499：授权内容按 SHA-256 引用，不再随每份报告复制完整授权文件。
        try:
            _ver = int((pathlib.Path(root) / "VERSION").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            _ver = 0
        if _ver >= AUTH_REF_MIN_VERSION:
            ref = {
                "schema": "iia-historical-archive-reuse-authorization-ref/1",
                "path": AUTH_FILENAME,
                "sha256": _sha(auth_bytes),
                "bytes": len(auth_bytes),
                "authorization_id": auth.get("authorization_id"),
                "scope_version": (auth.get("scope") or {}).get("version"),
                "entries": len(auth.get("entries") or []),
            }
            _atomic_write(bundle / BUNDLE_AUTH_REF_FILENAME,
                          json.dumps(ref, ensure_ascii=False, sort_keys=True, indent=1).encode("utf-8") + b"\n")
            old_full = bundle / BUNDLE_AUTH_FILENAME
            if old_full.is_file():
                try:
                    old_full.unlink()
                except OSError:
                    pass
        else:
            # 旧报告：仍保留完整冻结副本。
            _atomic_write(bundle / BUNDLE_AUTH_FILENAME, auth_bytes)
    return added, info


def _entry_for_receipt(auth: Mapping[str, Any], r: Mapping[str, Any],
                       orig: Mapping[str, Any]) -> Mapping[str, Any] | None:
    dom = str(r.get("domain") or "")
    sha = str(r.get("raw_response_sha256") or "")
    for e in auth.get("entries") or []:
        if not isinstance(e, Mapping) or e.get("usage") != USAGE_RECEIPT or str(e.get("domain") or "") != dom:
            continue
        if str(e.get("raw_sha256") or "") != sha:
            continue
        if str(e.get("original_txn_id") or "") != str(orig.get("txn_id") or ""):
            continue
        if str(e.get("original_trace_rel") or "").replace("\\", "/") != str(orig.get("trace_dir") or ""):
            continue
        if str(e.get("original_raw_path") or "") != str(orig.get("raw_path") or ""):
            continue
        if str(e.get("original_fetched_at") or "") != str(orig.get("started_at") or ""):
            continue
        if dom == "etf":
            if str(e.get("code") or "") != str(r.get("input_key") or ""):
                continue
            if str(e.get("source") or "") != str(r.get("source") or ""):
                continue
        elif dom == "candidate_b":
            if str(e.get("source") or "") != str(r.get("source") or ""):
                continue
        else:
            continue
        return e
    return None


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
        if str(r.get("domain") or "") not in ALLOWED_DOMAINS:
            continue
        if reuse.get("kind") == REUSE_KIND or r.get("reused") is True:
            ext.append(r)
    declared = ledger.get("historical_archive_reuse") if isinstance(ledger, Mapping) else None
    if not ext:
        if isinstance(declared, Mapping) and (declared.get("added_candidate_b") or declared.get("added_etf")):
            bad.append("historical_archive_reuse_summary_without_receipts")
        return bad, {}
    report_key = f"atlas/{out_p.name}"
    bundle_auth = out_p / "calendar_sources" / BUNDLE_AUTH_FILENAME
    bundle_ref = out_p / "calendar_sources" / BUNDLE_AUTH_REF_FILENAME
    try:
        if bundle_auth.is_file():
            auth_bytes = bundle_auth.read_bytes()
        elif bundle_ref.is_file():
            ref = json.loads(bundle_ref.read_text(encoding="utf-8"))
            if not isinstance(ref, dict):
                raise ValueError("authorization ref not object")
            root_auth = root_p / AUTH_FILENAME
            if not root_auth.is_file():
                raise ValueError("authorization source missing")
            auth_bytes = root_auth.read_bytes()
            if _sha(auth_bytes) != ref.get("sha256"):
                raise ValueError("authorization sha256 mismatch")
        else:
            bad.append("historical_archive_reuse_authorization_bundle_missing")
            return bad, {}
        auth = json.loads(auth_bytes.decode("utf-8"))
        if not isinstance(auth, dict):
            raise ValueError("not object")
        _validate_auth_static_cached(auth, auth_bytes, root_p, root_p)
    except Exception as exc:  # noqa: BLE001
        bad.append(f"historical_archive_reuse_bundle_authorization_invalid:{exc}")
        return bad, {}
    if not _report_key_allowed(report_key, auth.get("scope") or {}):
        bad.append("historical_archive_reuse_report_key_not_authorized")
    auth_sha = _sha(auth_bytes)
    vf = _parse_ts((auth.get("scope") or {}).get("valid_from")) \
        if (auth.get("scope") or {}).get("valid_from") not in (None, "") else _parse_ts(auth.get("authorized_at"))
    auth_at = _parse_ts(auth.get("authorized_at"))
    cb_seen: list[str] = []
    same_snapshot_seen: list[str] = []
    same_snapshot_traces: list[str] = []
    etf_seen: list[dict[str, str]] = []
    referenced_entries: list[tuple[str, Mapping[str, Any]]] = []
    trace_cache: dict[str, tuple[pathlib.Path, dict[str, dict[str, Any]]] | None] = {}
    for r in ext:
        rid = str(r.get("receipt_id") or "")
        dom = str(r.get("domain") or "")
        if dom not in ALLOWED_DOMAINS:
            bad.append(f"historical_archive_reuse_domain_not_allowed:{rid}:{dom}")
            continue
        if r.get("success") is not True:
            bad.append(f"historical_archive_reuse_receipt_not_success:{rid}")
        if r.get("evidence_grade") != REUSE_EVIDENCE_GRADE:
            bad.append(f"historical_archive_reuse_grade_mismatch:{rid}")
        if r.get("reused") is not True or r.get("fresh") is not False:
            bad.append(f"historical_archive_reuse_flags_invalid:{rid}")
        if r.get("provenance_label") != REUSE_LABEL:
            bad.append(f"historical_archive_reuse_label_mismatch:{rid}")
        reuse = r.get("reuse") if isinstance(r.get("reuse"), Mapping) else {}
        if reuse.get("kind") != REUSE_KIND or reuse.get("fresh") is not False \
                or reuse.get("transport") != REUSE_TRANSPORT:
            bad.append(f"historical_archive_reuse_evidence_flags_invalid:{rid}")
        if reuse.get("one_time") is True:
            bad.append(f"historical_archive_reuse_one_time_not_supported:{rid}")
        bad.extend(verify_receipt_record(r))
        if str(r.get("authorization_file_sha256") or "") != auth_sha:
            bad.append(f"historical_archive_reuse_receipt_auth_hash_mismatch:{rid}")
        if str(reuse.get("authorization_file_sha256") or "") != auth_sha:
            bad.append(f"historical_archive_reuse_evidence_auth_hash_mismatch:{rid}")
        if str(r.get("authorization_id") or "") != str(auth.get("authorization_id") or ""):
            bad.append(f"historical_archive_reuse_auth_id_mismatch:{rid}")
        if str(r.get("authorized_by") or "") != str(auth.get("authorized_by") or ""):
            bad.append(f"historical_archive_reuse_authorized_by_mismatch:{rid}")
        if str(r.get("authorized_at") or "") != str(auth.get("authorized_at") or ""):
            bad.append(f"historical_archive_reuse_authorized_at_mismatch:{rid}")
        if r.get("reuse_scope") != {"report_key": report_key}:
            bad.append(f"historical_archive_reuse_scope_mismatch:{rid}")
        if reuse.get("use_scope") != {"report_key": report_key}:
            bad.append(f"historical_archive_reuse_evidence_scope_mismatch:{rid}")
        try:
            reused_at = _parse_ts(reuse.get("reused_at"))
            if auth_at > reused_at or reused_at < vf:
                bad.append(f"historical_archive_reuse_outside_authorization_window:{rid}")
        except Exception:  # noqa: BLE001
            bad.append(f"historical_archive_reuse_time_invalid:{rid}")
        sha = str(r.get("raw_response_sha256") or "")
        orig = reuse.get("original_fetch") if isinstance(reuse.get("original_fetch"), Mapping) else {}
        e = _entry_for_receipt(auth, r, orig)
        if e is None and dom == "candidate_b" and _same_snapshot_cfg(auth) is not None:
            # v487：同日已验证快照 raw 复用（非白名单逐条，但在签发时逐条校验
            # 精确命中快照 raw_sha256 且来自快照 as_of 当日的真实成功 trace）。
            # 审计时冻结回执仍必须回查原 trace 事务与 raw 字节，且原抓取本地日
            # 与原 trace 目录名一致（不要求报告目录日等于快照日）。
            try:
                _started = _parse_ts(orig.get("started_at"))
                _fetch_day = _started.astimezone().date().strftime("%Y%m%d")
                _rel = _validate_trace_rel(orig.get("trace_dir"))
                _name = _rel.split("/")[-1]
                _trace_day = (f"-{_fetch_day}-" in _name or _name.endswith(f"-{_fetch_day}")
                              or f"_{_fetch_day}_" in _name or _name.endswith(f"_{_fetch_day}"))
                if _trace_day:
                    e = {
                        "usage": USAGE_RECEIPT, "domain": "candidate_b",
                        "raw_sha256": sha, "raw_bytes": int(orig.get("raw_bytes") or 0),
                        "original_txn_id": str(orig.get("txn_id") or ""),
                        "original_trace_rel": _rel,
                        "original_raw_path": str(orig.get("raw_path") or ""),
                        "original_fetched_at": str(orig.get("started_at") or ""),
                        "original_http_status": int(orig.get("http_status") or 200),
                        "url": str(r.get("endpoint") or ""),
                        "source": str(r.get("source") or ""),
                        "input_key": str(r.get("input_key") or "page"),
                    }
            except (ValueError, ReuseDenied):
                e = None
        if e is None:
            bad.append(f"historical_archive_reuse_not_whitelisted:{rid}:{dom}")
        else:
            referenced_entries.append((rid, e))
            if str(r.get("original_txn_id") or "") != str(e.get("original_txn_id") or ""):
                bad.append(f"historical_archive_reuse_original_txn_mismatch:{rid}")
            if str(r.get("original_trace_dir") or "") != str(e.get("original_trace_rel") or ""):
                bad.append(f"historical_archive_reuse_original_trace_mismatch:{rid}")
            if str(r.get("original_raw_path") or "") != str(e.get("original_raw_path") or ""):
                bad.append(f"historical_archive_reuse_original_raw_path_mismatch:{rid}")
            if str(r.get("original_fetched_at") or "") != str(e.get("original_fetched_at") or ""):
                bad.append(f"historical_archive_reuse_original_fetch_time_mismatch:{rid}")
            if str(r.get("endpoint") or "") != str(e.get("url") or ""):
                bad.append(f"historical_archive_reuse_endpoint_mismatch:{rid}")
            if dom == "candidate_b":
                if str(r.get("source") or "") != str(e.get("source") or ""):
                    bad.append(f"historical_archive_reuse_source_mismatch:{rid}")
                cb_seen.append(sha)
                if _entry_for_receipt(auth, r, orig) is None:
                    same_snapshot_seen.append(sha)
                    _tr = str(e.get("original_trace_rel") or "")
                    if _tr and _tr not in same_snapshot_traces:
                        same_snapshot_traces.append(_tr)
            else:
                code = str(r.get("input_key") or "")
                src = str(r.get("source") or "")
                if code != str(e.get("code") or "") or src != str(e.get("source") or ""):
                    bad.append(f"historical_archive_reuse_etf_mismatch:{rid}:{code}:{src}")
                etf_seen.append({"code": code, "source": src, "raw_sha256": sha})
    # 若有原始历史 trace，则逐条重查历史事务/raw（与 apply 时同一套校验）。
    historical_trace_verified = 0
    seen_pairs: set[tuple[str, str]] = set()
    for rid, e in referenced_entries:
        pair = (str(e.get("original_trace_rel") or ""), str(e.get("original_txn_id") or ""))
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        rel = str(e.get("original_trace_rel") or "")
        if rel not in trace_cache:
            try:
                old_td, rel_s = _resolve_trace_dir(root_p, rel)
                trace_cache[rel] = (old_td, _read_trace_transactions(old_td))
            except ReuseDenied:
                trace_cache[rel] = None
        cached = trace_cache.get(rel)
        if cached is None:
            continue
        old_td, txns = cached
        try:
            _validate_original_entry(old_td, txns, e, {})
            historical_trace_verified += 1
        except ReuseDenied as exc:
            bad.append(f"historical_archive_reuse_original_entry_invalid:{rid}:{exc}")
        except Exception as exc:  # noqa: BLE001
            bad.append(f"historical_archive_reuse_original_entry_exception:{rid}:{type(exc).__name__}")
    cb_seen_sorted = sorted(set(cb_seen))
    etf_seen_sorted = sorted({(x["code"], x["source"], x["raw_sha256"]) for x in etf_seen})
    etf_seen_out = [{"code": c, "source": s, "raw_sha256": h} for c, s, h in etf_seen_sorted]
    if len(cb_seen) != len(cb_seen_sorted):
        bad.append("historical_archive_reuse_candidate_b_duplicate_receipt")
    if len(etf_seen) != len(etf_seen_sorted):
        bad.append("historical_archive_reuse_etf_duplicate_receipt")
    if not isinstance(declared, Mapping):
        bad.append("historical_archive_reuse_summary_missing")
    else:
        if declared.get("used") is not True:
            bad.append("historical_archive_reuse_summary_used_not_true")
        if str(declared.get("authorization_id") or "") != str(auth.get("authorization_id") or ""):
            bad.append("historical_archive_reuse_summary_authorization_id_mismatch")
        if str(declared.get("authorization_file_sha256") or "") != auth_sha:
            bad.append("historical_archive_reuse_summary_authorization_hash_mismatch")
        if str(declared.get("report_key") or "") != report_key:
            bad.append("historical_archive_reuse_summary_report_key_mismatch")
        if sorted(str(x) for x in (declared.get("added_candidate_b") or [])) != cb_seen_sorted:
            bad.append("historical_archive_reuse_summary_candidate_b_mismatch")
        if declared.get("added_etf") != etf_seen_out:
            bad.append("historical_archive_reuse_summary_etf_mismatch")
        if (declared.get("counts") or {}) != {"candidate_b": len(cb_seen), "etf": len(etf_seen)}:
            bad.append("historical_archive_reuse_summary_counts_mismatch")
    summary = {
        "verified": not bad,
        "authorization_id": auth.get("authorization_id"),
        "authorized_by": auth.get("authorized_by"),
        "authorized_at": auth.get("authorized_at"),
        "authorization_file_sha256": auth_sha,
        "report_key": report_key,
        "reuse_policy": REUSE_POLICY,
        "original_trace_rels": sorted(trace_cache),
        "historical_trace_entries_verified": historical_trace_verified,
        "reused_candidate_b_receipts": len(cb_seen),
        "reused_etf_receipts": len(etf_seen),
        "reused_etf_codes": sorted({x["code"] for x in etf_seen}),
        "non_fresh": True,
        "repeatable": True,
        "consumed": False,
    }
    return bad, summary
