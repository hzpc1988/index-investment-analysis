# -*- coding: utf-8 -*-
"""v470 single-profile P1a raw receipts.

Builds a P1a raw receipt ledger for one single-index report from an actual
p1a_trace run. Expected domains are the inputs a single-index report consumes:
index fundamental / fs slices / tracking-fund / universe list / index metadata /
official scheme pages / official calendar source pages + static calendar file.
Raw wire bytes are archived under `<root>/.iia_traces/<trace_dir.name>/raw/`.
The ledger and archive manifest keep the shared atlas schema, while the single
profile adds strict coverage recomputation in ``verify_single_ledger``.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
import datetime as dt
import hashlib
import json
import pathlib
import re
import urllib.parse
from typing import Any

import p1a_raw_receipts as PR

RAW_NAME = "p1a_raw_receipts.json"
NORMALIZED_SCHEMA = "iia-single-source-receipts/1"

#: 官方日历来源角色契约：四个官方信源 + 国务院节假日安排均在契约内；不从账本
#: 自报的 sources 反推“最少几个”。深交所是正式配置来源（每次运行真实尝试），
#: 其失败尝试同样必须出现在 P1a 回执里；仅当其余官方来源完整补足时才不阻断。
#: 证监会官方原文 URL 尚未找到：若日历报告的 declared_unavailable_official_sources
#: 声明了它，则允许该角色没有成功/失败回执（绝不伪装成已抓取）。
CALENDAR_SOURCE_ROLES: tuple[str, ...] = (
    "sse_annual_closures", "szse_closure_notice", "csrc_holiday_notice",
    "chinaclear_settlement_notice", "govcn_holiday_notice",
)
CALENDAR_REQUIRED_SUCCESS_ROLES: tuple[str, ...] = (
    "sse_annual_closures", "chinaclear_settlement_notice", "govcn_holiday_notice",
)
CALENDAR_TOLERATED_ATTEMPT_ROLES: tuple[str, ...] = (
    "szse_closure_notice",
)
MIN_SLICES: dict[str, int] = {
    "index_fundamental": 3,
    "index_fs": 3,
    "index_tracking": 1,
    "universe": 1,
    "index_meta": 1,
}
BASE_DOMAINS: tuple[str, ...] = (
    "index_fundamental", "index_fs", "index_tracking", "universe", "index_meta",
    "official_calendar_static", "official_calendar_source",
)
SCHEME_DOMAINS: tuple[str, ...] = ("csindex_scheme", "cnindex_scheme")
_DAY_RE = re.compile(r"^\d{8}$")
_AREA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_CSINDEX_INFO_RE = re.compile(
    r"/csindex-home/indexInfo/(index-basic-info|index-feature)/([^/?#]+)")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _write(path: pathlib.Path, data: bytes) -> None:
    PR._atomic_write(path, data)


def _payload(receipt: Mapping[str, Any]) -> dict[str, Any]:
    rp = receipt.get("request_params_redacted")
    if isinstance(rp, Mapping) and isinstance(rp.get("payload_redacted"), Mapping):
        return dict(rp["payload_redacted"])
    return {}


def _first_code(payload: Mapping[str, Any]) -> str:
    for key in ("stockCodes", "stockCode", "codes", "code", "indexCode", "fundCode"):
        val = payload.get(key)
        if isinstance(val, (list, tuple)):
            val = val[0] if val else None
        if val is not None and not isinstance(val, bool):
            s = str(val).strip()
            if s:
                return s
    return ""


def _date_value(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    try:
        dt.date.fromisoformat(s)
    except ValueError:
        return ""
    return s


def _payload_digest(path: str, payload: Mapping[str, Any]) -> str:
    clean = {str(k): v for k, v in payload.items() if str(k).lower() not in ("token", "token_redacted")}
    return _sha(PR._canonical_bytes({"path": path, "payload": clean}))[:12]


def _slice_key(area: str, code: str, path: str, payload: Mapping[str, Any], *,
               table: str = "") -> tuple[str, bool]:
    start = _date_value(payload.get("startDate"))
    end = _date_value(payload.get("endDate"))
    metrics = payload.get("metricsList")
    structured = bool(start and end and start <= end and isinstance(metrics, list) and metrics)
    digest = _payload_digest(path, payload)
    if not structured:
        prefix = f"{area}:{code}"
        if table:
            prefix += f":{table}"
        return f"{prefix}:unsliced:{digest}", False
    prefix = f"{area}:{code}"
    if table:
        prefix += f":{table}"
    return f"{prefix}:{start}..{end}:{digest}", True


def _valid_slice_receipt(domain: str, r: Mapping[str, Any]) -> bool:
    payload = _payload(r)
    start = _date_value(payload.get("startDate"))
    end = _date_value(payload.get("endDate"))
    metrics = payload.get("metricsList")
    return bool(start and end and start <= end and isinstance(metrics, list) and metrics
                and _first_code(payload))


def _classify_receipt(r: Mapping[str, Any], area: str, code: str,
                      cal_role_by_sha: Mapping[str, str], fallback_code: str = "",
                      cal_role_by_url: Mapping[str, str] | None = None) -> tuple[str, str, str]:
    """从 endpoint/请求参数重算 single 域与切片 key；绝不信任回执自报 domain/key。"""
    src = str(r.get("source") or "")
    endpoint = str(r.get("endpoint") or "")
    parts = urllib.parse.urlsplit(endpoint)
    path = parts.path or endpoint
    host = (parts.hostname or "").lower()
    payload = _payload(r)
    # 只从请求体参数取代码；trace 的 input_key 可能是 URL 尾段 "index"，
    # 不能用来兜底，否则全量清单会被误认成元数据。fallback_code 仅为旧调用兼容保留。
    req_code = _first_code(payload)
    area_tx = PR._area_from(path + " " + endpoint)
    raw_sha = str(r.get("raw_response_sha256") or "")

    if src == "official_calendar_static_file" or endpoint.startswith("file://market_calendar.json"):
        return "official_calendar_static", "cn", "cn"

    m = _CSINDEX_INFO_RE.search(path)
    if m:
        kind = "basic-info" if m.group(1) == "index-basic-info" else "feature"
        c = m.group(2) or req_code
        a = area if c == code else (area_tx or area)
        return "csindex_scheme", f"{a}:{c}:{kind}", a
    if host.endswith("cnindex.com.cn"):
        low = path.lower()
        kind = ""
        if "/index/selectindexbycode" in low:
            kind = "selectIndexByCode"
        elif "/index-intro" in low:
            kind = "index-intro"
        elif "/sample-detail" in low:
            kind = "sample-detail"
        if kind:
            c = req_code or code
            a = area if c == code else (area_tx or area)
            return "cnindex_scheme", f"{a}:{c}:{kind}", a

    if src.startswith("candidate_b"):
        return "other", f"{src}:{req_code or 'page'}", area_tx

    if "/index/fundamental" in path:
        a = area_tx or area
        key, _ = _slice_key(a, req_code or "unknown", path, payload)
        return "index_fundamental", key, a
    if "/index/fs" in path:
        a = area_tx or area
        tail = path.split("/index/fs", 1)[1].strip("/")
        table = tail.split("/", 1)[0] if tail else ""
        key, _ = _slice_key(a, req_code or "unknown", path, payload, table=table)
        return "index_fs", key, a
    if "tracking-fund" in path:
        a = area_tx or area
        return "index_tracking", f"{a}:{req_code or 'unknown'}", a
    if path.endswith("/index") and (src.startswith("lixinger") or host == "open.lixinger.com" or not src):
        a = area_tx or area
        if req_code:
            return "index_meta", f"{a}:{req_code}", a
        return "universe", f"{a}:list", a
    if cal_role_by_url:
        ep = str(endpoint or "").strip().rstrip("/")
        if ep and ep in cal_role_by_url:
            return "official_calendar_source", f"cn:{cal_role_by_url[ep]}", "cn"
    if raw_sha and raw_sha in cal_role_by_sha:
        role = str(cal_role_by_sha[raw_sha])
        return "official_calendar_source", f"cn:{role}", "cn"
    return "other", f"{src or 'unknown'}:{req_code or 'page'}", area_tx


def _calendar_role_map(cal_prov: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(cal_prov, Mapping):
        return out
    for src in cal_prov.get("sources") or []:
        if not isinstance(src, Mapping):
            continue
        # 失败来源的空 body sha256(e3b0…)不是成功 raw 的身份，不能用于把其它
        # 网络失败事务误归到某个官方日历来源；失败尝试只按 endpoint URL 归类。
        if src.get("ok") is False:
            continue
        role = str(src.get("role") or "")
        raw_sha = str(src.get("raw_sha256") or "")
        if role and PR._is_hash(raw_sha):
            out[raw_sha] = role
    return out


def _calendar_url_role_map(cal_prov: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(cal_prov, Mapping):
        return out
    for src in cal_prov.get("sources") or []:
        if not isinstance(src, Mapping):
            continue
        role = str(src.get("role") or "")
        url = str(src.get("url") or "").strip().rstrip("/")
        if role and url:
            out[url] = role
    return out


def _calendar_role_plan(cal_prov: Any) -> tuple[tuple[str, ...], set[str]]:
    """返回 (effective_required_roles, tolerated_attempt_roles)。

    优先采用日历报告实际配置的 sources（含 failure_tolerated 标记）；若来源里
    缺失某个契约角色且未被 declared_unavailable_official_sources 声明，则仍要求
    该角色（fail-closed，不允许静默删掉官方来源）。
    """
    declared: set[str] = set()
    if isinstance(cal_prov, Mapping):
        for x in cal_prov.get("declared_unavailable_official_sources") or []:
            if isinstance(x, Mapping) and x.get("role"):
                declared.add(str(x["role"]))
    sources = cal_prov.get("sources") if isinstance(cal_prov, Mapping) else None
    if isinstance(sources, list) and sources:
        known: set[str] = set()
        tolerated: set[str] = set()
        for s in sources:
            if not isinstance(s, Mapping):
                continue
            role = str(s.get("role") or "")
            if not role:
                continue
            known.add(role)
            if s.get("failure_tolerated") is True:
                tolerated.add(role)
        roles = tuple(r for r in CALENDAR_SOURCE_ROLES if r in known or r in declared)
    else:
        roles = tuple(r for r in CALENDAR_SOURCE_ROLES if r not in declared)
        tolerated = set(CALENDAR_TOLERATED_ATTEMPT_ROLES)
    required = tuple(r for r in roles if r not in declared)
    return required, tolerated & set(required)


def _domain_plan(receipts: list[dict[str, Any]], area: str, code: str,
                 cal_prov: Any = None) -> tuple[dict[str, set[str]], dict[str, int]]:
    """独立期望键集合 + 最少切片数；键来自已重算回执的 domain/input_key。"""
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in receipts:
        by[str(r.get("domain") or "")].append(r)
    target = f"{area}:{code}"
    names = list(BASE_DOMAINS) + [d for d in SCHEME_DOMAINS if by.get(d)]
    required: dict[str, set[str]] = {}
    minima: dict[str, int] = {}
    for name in names:
        rows = by.get(name, [])
        if name in ("index_fundamental", "index_fs"):
            req = {str(r.get("input_key") or "") for r in rows
                   if str(r.get("input_key") or "").startswith(target + ":")}
            req.discard("")
            minimum = MIN_SLICES[name]
        elif name == "index_tracking":
            req, minimum = {target}, 1
        elif name == "universe":
            req, minimum = {f"{area}:list"}, 1
        elif name == "index_meta":
            req, minimum = {target}, 1
        elif name == "official_calendar_static":
            req, minimum = {"cn"}, 1
        elif name == "official_calendar_source":
            required_roles, _tol = _calendar_role_plan(cal_prov)
            req = {f"cn:{role}" for role in required_roles}
            minimum = len(req)
        elif name in SCHEME_DOMAINS:
            req = {str(r.get("input_key") or "") for r in rows
                   if str(r.get("input_key") or "").startswith(target + ":")}
            req.discard("")
            minimum = 1
        else:
            continue
        required[name] = req
        minima[name] = minimum
    return required, minima


def _compute_domains(receipts: list[dict[str, Any]], area: str, code: str,
                     cal_prov: Any = None) -> dict[str, Any]:
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in receipts:
        by[str(r.get("domain") or "")].append(r)
    required, minima = _domain_plan(receipts, area, code, cal_prov)
    out: dict[str, Any] = {}
    for name in required:
        rows = by.get(name, [])
        succ = [r for r in rows if r.get("success") is True]
        got = {str(r.get("input_key") or "") for r in succ}
        attempted = {str(r.get("input_key") or "") for r in rows}
        present = set(got)
        if name == "official_calendar_source":
            _required_roles, tolerated_roles = _calendar_role_plan(cal_prov)
            present |= {f"cn:{role}" for role in tolerated_roles if f"cn:{role}" in attempted}
        req = required[name]
        minimum = minima[name]
        covered = len(req & present)
        required_count = max(len(req), minimum)
        missing = sorted(req - present)
        if required_count > len(req):
            missing.append(f"minimum_slices:{minimum}:observed:{len(req)}")
        entry: dict[str, Any] = {
            "required": required_count,
            "covered": covered,
            "missing": missing[:50],
            "missing_count": required_count - covered,
            "success_receipts": len(succ),
            "failed_attempts": len(rows) - len(succ),
            "required_keys": sorted(req)[:50],
            "observed_success_keys": sorted(got)[:50],
            "observed_attempted_keys": sorted(attempted)[:50],
            "minimum_slices": minimum,
        }
        out[name] = entry
    return out


def _requirement_errors(receipts: list[dict[str, Any]], area: str, code: str,
                        cal_prov: Any) -> list[str]:
    """独立于账本自报 domains 的 single 最低覆盖校验。"""
    errs: list[str] = []
    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in receipts:
        by[str(r.get("domain") or "")].append(r)
    target = f"{area}:{code}"
    for name in BASE_DOMAINS:
        if name not in by:
            errs.append(f"domain_missing:{name}")
    # 切片域不仅看 key 数，还要求成功回执的请求参数本身是完整日期+metrics 切片。
    for name in ("index_fundamental", "index_fs"):
        good = {str(r.get("input_key") or "") for r in by.get(name, [])
                if r.get("success") is True
                and str(r.get("input_key") or "").startswith(target + ":")
                and _valid_slice_receipt(name, r)}
        need = MIN_SLICES[name]
        if len(good) < need:
            errs.append(f"min_success_slices:{name}:{len(good)}<{need}")
    for name, need in (("index_tracking", 1), ("universe", 1), ("index_meta", 1)):
        keys = {str(r.get("input_key") or "") for r in by.get(name, [])
                if r.get("success") is True}
        if name == "index_tracking" and target not in keys:
            errs.append("index_tracking_not_covered")
        elif name == "universe" and f"{area}:list" not in keys:
            errs.append("universe_list_not_covered")
        elif name == "index_meta" and target not in keys:
            errs.append("index_meta_not_covered")
    if area == "cn":
        cs_ok = any(r.get("success") is True and r.get("domain") == "csindex_scheme"
                    and r.get("input_key") == f"{target}:basic-info" for r in receipts)
        cni_ok = any(r.get("success") is True and r.get("domain") == "cnindex_scheme"
                     and r.get("input_key") == f"{target}:selectIndexByCode" for r in receipts)
        if not (cs_ok or cni_ok):
            errs.append("official_scheme_core_not_covered")
    static_ok = any(r.get("success") is True and r.get("domain") == "official_calendar_static"
                    and r.get("input_key") == "cn" for r in receipts)
    if not static_ok:
        errs.append("official_calendar_static_not_covered")
    cal_keys = {str(r.get("input_key") or "") for r in by.get("official_calendar_source", [])
                if r.get("success") is True}
    cal_attempted = {str(r.get("input_key") or "") for r in by.get("official_calendar_source", [])}
    required_roles, tolerated_roles = _calendar_role_plan(cal_prov)
    for role in required_roles:
        key = f"cn:{role}"
        if role in tolerated_roles:
            # 必需尝试、但当其他官方来源完整补足时允许失败：成功或失败尝试都算
            # 已在回执中如实记录；没有尝试记录仍然失败。
            if key not in cal_attempted:
                errs.append(f"calendar_source_attempt_not_recorded:{role}")
        elif key not in cal_keys:
            errs.append(f"calendar_source_not_covered:{role}")
    if not isinstance(cal_prov, Mapping) or cal_prov.get("verified") is not True:
        errs.append("calendar_provenance_not_verified")
    return errs


def _normalized_body(cal_sha: str, area: str, code: str, day: str) -> dict[str, Any]:
    iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
    sr_body: dict[str, Any] = {
        "schema": NORMALIZED_SCHEMA,
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "area": area, "code": code, "as_of": iso,
        "receipts": [{
            "receipt_id": "official_calendar:cn:snapshot", "domain": "official_calendar",
            "source": "market_calendar.json",
            "raw_response_sha256": cal_sha, "canonical_payload_sha256": cal_sha,
            "evidence_grade": "normalized_static_snapshot",
        }],
    }
    sr_body["canonical_payload_sha256"] = _sha(PR._canonical_bytes(sr_body))
    return sr_body


def _normalized_errors(normalized: Any, ledger: Mapping[str, Any], receipts: list[dict[str, Any]],
                       area: str, code: str, day: str) -> list[str]:
    bad: list[str] = []
    if not isinstance(normalized, Mapping):
        return ["normalized_ledger_missing"]
    if normalized.get("schema") != NORMALIZED_SCHEMA:
        bad.append("normalized_schema_mismatch")
    if normalized.get("area") != area or normalized.get("code") != code:
        bad.append("normalized_coords_mismatch")
    if normalized.get("as_of") != f"{day[:4]}-{day[4:6]}-{day[6:]}":
        bad.append("normalized_as_of_mismatch")
    body = {k: v for k, v in normalized.items() if k != "canonical_payload_sha256"}
    if normalized.get("canonical_payload_sha256") != _sha(PR._canonical_bytes(body)):
        bad.append("normalized_self_hash_mismatch")
    cal_hashes = {str(r.get("raw_response_sha256") or "") for r in receipts
                  if r.get("success") is True and r.get("domain") == "official_calendar_static"
                  and r.get("input_key") == "cn"}
    if len(cal_hashes) != 1 or not PR._is_hash(next(iter(cal_hashes))):
        bad.append("normalized_calendar_source_unavailable")
        cal_sha = ""
    else:
        cal_sha = next(iter(cal_hashes))
    recs = normalized.get("receipts") if isinstance(normalized.get("receipts"), list) else []
    if len(recs) != 1 or not isinstance(recs[0], Mapping):
        bad.append("normalized_calendar_receipt_cardinality")
    else:
        r = recs[0]
        if r.get("domain") != "official_calendar":
            bad.append("normalized_calendar_domain_mismatch")
        if r.get("raw_response_sha256") != cal_sha or r.get("canonical_payload_sha256") != cal_sha:
            bad.append("normalized_calendar_hash_not_bound_to_static")
    if ledger.get("normalized_receipts_sha256") != _sha(PR._canonical_bytes(normalized)):
        bad.append("normalized_ledger_digest_not_bound")
    return bad


def build(root: pathlib.Path, out_dir: pathlib.Path, area: str, code: str, day: str,
          trace_dir: pathlib.Path, *, calendar_report_path: pathlib.Path | None = None) -> dict[str, Any]:
    root, out_dir, trace_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve(), pathlib.Path(trace_dir).resolve()
    trace_dir, _archive_rel = PR.normalize_trace_archive(root, trace_dir)
    txs, idx = PR._read_trace(trace_dir)
    receipts: list[dict[str, Any]] = []
    fallback_codes: list[str] = []
    missing_raw: list[str] = []
    prepared: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for tx in txs:
        wire_sha = str(tx.get("raw_response_sha256") or "")
        stored_sha = str(tx.get("raw_stored_sha256") or wire_sha)
        raw_path = str(tx.get("raw_path") or "")
        rb = trace_dir / raw_path if raw_path else None
        ok_raw = bool(rb and rb.is_file() and PR._is_hash(stored_sha) and _sha(rb.read_bytes()) == stored_sha)
        if not ok_raw and (wire_sha or raw_path):
            missing_raw.append(str(tx.get("txn_id")))
        prepared.append((tx, {"raw_sha": wire_sha if ok_raw else "", "stored_sha": stored_sha if ok_raw else "",
                              "raw_path": raw_path if ok_raw else "", "raw_bytes": rb.stat().st_size if ok_raw and rb else 0}))
    cal_rep_path = pathlib.Path(calendar_report_path) if calendar_report_path else out_dir / "calendar_provenance_report.json"
    cal_prov: dict[str, Any] = {"verified": False, "status": "report_missing", "failures": ["calendar_provenance_report.json missing"]}
    cal_rep: dict[str, Any] = {}
    if cal_rep_path.is_file():
        try:
            import calendar_provenance as CP
            cal_rep = json.loads(cal_rep_path.read_text(encoding="utf-8"))
            cv = CP.verify_calendar_provenance(root / "market_calendar.json", cal_rep_path, trace_dir=trace_dir)
            cal_prov = {k: cv.get(k) for k in ("verified", "status", "failures", "warnings", "difference_count")}
            cal_prov["report_file_sha256"] = _sha(cal_rep_path.read_bytes())
            cal_prov["report_canonical_payload_sha256"] = cal_rep.get("canonical_payload_sha256")
            cal_prov["calendar_canonical_sha256"] = cal_rep.get("calendar_canonical_sha256")
            cal_prov["rule_version"] = cal_rep.get("rule_version")
            cal_prov["parser_version"] = cal_rep.get("parser_version")
            cal_prov["evidence"] = cal_rep.get("evidence")
            cal_prov["sources"] = [
                {"role": s.get("role"), "url": s.get("url"),
                 "raw_sha256": (s.get("fetch") or {}).get("raw_sha256"),
                 "http_status": (s.get("fetch") or {}).get("http_status"),
                 "ok": bool((s.get("fetch") or {}).get("ok")),
                 "reused": bool((s.get("fetch") or {}).get("reused")),
                 "failure_tolerated": bool(s.get("failure_tolerated"))}
                for s in (cal_rep.get("sources") or [])
                if isinstance(s, dict) and s.get("optional") is not True]
            cal_prov["optional_sources"] = CP.public_optional_sources(cal_rep)
            cal_prov["tolerated_sources"] = CP.public_tolerated_sources(cal_rep)
            _cal_evidence = cal_rep.get("evidence") or {}
            cal_prov["declared_unavailable_official_sources"] = list(
                _cal_evidence.get("declared_unavailable_official_sources") or [])
            cal_prov["configured_official_source_roles"] = list(
                _cal_evidence.get("configured_official_source_roles") or [])
            cal_prov["tolerated_failure_roles"] = list(
                _cal_evidence.get("tolerated_failure_roles") or [])
            try:
                import historical_archive_reuse as HAR
                cal_prov["reused_sources"] = HAR.public_reused_sources(cal_rep)
                if cv.get("verified") is True and cal_prov["reused_sources"]:
                    _rows = HAR.reused_calendar_receipts(
                        root, out_dir, trace_dir, cal_rep, day=day,
                        parser_version=str(cal_rep.get("parser_version") or "calendar-provenance/1"))
                    _have = {(str(r.get("raw_response_sha256") or ""), str(r.get("domain") or ""))
                             for r in receipts}
                    _added: list[str] = []
                    for _rr in _rows:
                        _key = (str(_rr.get("raw_response_sha256") or ""), str(_rr.get("domain") or ""))
                        if _key in _have:
                            continue
                        receipts.append(_rr)
                        _have.add(_key)
                        _added.append(str(_rr.get("receipt_id") or ""))
                    cal_prov["reused_receipt_ids"] = _added
            except Exception as _reuse_exc:  # noqa: BLE001
                cal_prov["verified"] = False
                cal_prov.setdefault("failures", []).append(
                    f"reuse_receipt_build_failed:{type(_reuse_exc).__name__}: {_reuse_exc}")
        except Exception as exc:  # noqa: BLE001
            cal_prov = {"verified": False, "status": "exception", "failures": [f"{type(exc).__name__}: {exc}"]}
    for tx, it in prepared:
        src = str(tx.get("source") or "")
        http_status = tx.get("http_status")
        business = str(tx.get("business_status") or "")
        raw_abs = trace_dir / it["raw_path"] if it["raw_path"] else None
        if http_status == 200 and it["raw_sha"] and src == "sse_eod" and raw_abs and raw_abs.is_file():
            try:
                b = raw_abs.read_bytes()
                if b[:2] == b"\x1f\x8b":
                    import gzip as _gz
                    b = _gz.decompress(b)
                jo = json.loads(b.decode("utf-8"))
                if isinstance(jo, dict) and isinstance(jo.get("kline"), list):
                    business = "ok"
            except Exception:  # noqa: BLE001
                pass
        success = bool(it["raw_sha"] and isinstance(http_status, int) and 200 <= http_status < 300
                       and business in ("ok", "success", "no_data", "empty", "ok_empty"))
        if business.startswith("error") or "http_" in business:
            success = False
        ev = "live_raw_http" if success else ("live_http_error_recorded" if it["raw_sha"] or http_status else "live_network_error_recorded")
        _rp = {"payload_redacted": tx.get("request_payload_redacted"), "query_redacted": tx.get("query_redacted") or ""}
        receipts.append({
            "receipt_id": str(tx.get("txn_id") or ""), "domain": "", "input_key": "",
            "source": src, "endpoint": tx.get("endpoint") or PR._path_of(tx), "method": tx.get("method") or "GET",
            "request_fingerprint_sha256": tx.get("request_fingerprint_sha256") or "",
            "request_params_redacted": _rp,
            "as_of": str(tx.get("as_of") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
            "data_date": str(tx.get("data_date") or f"{day[:4]}-{day[4:6]}-{day[6:]}"),
            "fetch_started_at": tx.get("started_at") or "", "fetch_ended_at": tx.get("ended_at") or "",
            "http_status": http_status, "business_status": business,
            "attempt_index": int(tx.get("attempt_index") or 1), "is_retry": bool(tx.get("is_retry")) or int(tx.get("attempt_index") or 1) > 1,
            "rate_limit_headers": tx.get("rate_limit_headers") or {}, "pagination_complete": tx.get("pagination_complete", True),
            "parser_version": tx.get("parser_version") or "p1a-trace/1", "unit_currency": tx.get("unit_currency") or "",
            "raw_response_sha256": it["raw_sha"], "raw_response_bytes": int(tx.get("raw_response_bytes") or it["raw_bytes"] or 0),
            "raw_stored_sha256": it["stored_sha"], "raw_redacted": bool(tx.get("raw_redacted")),
            "raw_response_path": it["raw_path"],
            "canonical_payload_sha256": str(tx.get("canonical_payload_sha256") or tx.get("raw_decoded_sha256") or it["raw_sha"] or ""),
            "canonicalization_version": PR.CANON_VERSION, "evidence_grade": ev, "area": "",
            "success": success, "is_retry_attempt": int(tx.get("attempt_index") or 1) > 1,
            "page": tx.get("page"), "error_type": tx.get("error_type") or "",
        })
        fallback_codes.append(str(tx.get("input_key") or ""))
    # static official calendar file (hash-bound local derivative; not an HTTP claim)
    cal = root / "market_calendar.json"
    cal_sha = ""
    if cal.is_file():
        b = cal.read_bytes(); cal_sha = _sha(b)
        rawdir = trace_dir / "raw"; rawdir.mkdir(parents=True, exist_ok=True)
        cp = rawdir / f"static-calendar-{cal_sha}.json"
        if not cp.exists():
            cp.write_bytes(b)
        receipts.append({
            "receipt_id": "static:official_calendar:cn", "domain": "official_calendar_static", "input_key": "cn",
            "source": "official_calendar_static_file", "endpoint": "file://market_calendar.json", "method": "FILE",
            "request_fingerprint_sha256": _sha(b"official_calendar:cn"), "request_params_redacted": {"path": "market_calendar.json"},
            "as_of": f"{day[:4]}-{day[4:6]}-{day[6:]}", "data_date": f"{day[:4]}-{day[4:6]}-{day[6:]}",
            "fetch_started_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "fetch_ended_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "http_status": 200, "business_status": "ok", "attempt_index": 1, "is_retry": False,
            "rate_limit_headers": {}, "pagination_complete": True, "parser_version": "official-calendar/1", "unit_currency": "",
            "raw_response_sha256": cal_sha, "raw_response_bytes": len(b), "raw_response_path": f"raw/{cp.name}",
            "canonical_payload_sha256": cal_sha, "canonicalization_version": PR.CANON_VERSION,
            "evidence_grade": "static_official_file", "area": "cn", "success": True, "is_retry_attempt": False, "page": None, "error_type": "",
        })
        fallback_codes.append("")

    # 全量按 endpoint/请求参数重算域与切片 key；scheme/元数据/清单不再混入 other/universe。
    role_by_sha = _calendar_role_map(cal_prov)
    role_by_url = _calendar_url_role_map(cal_prov)
    for i, r in enumerate(receipts):
        dom, key, area_eff = _classify_receipt(r, area, code, role_by_sha,
                                               fallback_codes[i] if i < len(fallback_codes) else "",
                                               role_by_url)
        r["domain"], r["input_key"], r["area"] = dom, key, area_eff

    success_receipts = [r for r in receipts if r["success"]]
    domains = _compute_domains(receipts, area, code, cal_prov)
    req_errors = _requirement_errors(receipts, area, code, cal_prov)
    total_missing = sum(int(d["missing_count"]) for d in domains.values())
    p1a_complete = bool(total_missing == 0 and not missing_raw and not req_errors and cal_sha)

    # v497：只写原始回执；静态日历绑定直接走原始回执，不再生成 source_receipts。
    ledger: dict[str, Any] = {
        "schema": PR.SCHEMA, "receipt_kind": "p1a-live-http-raw-receipts (wire bytes archived; single profile)",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "day": day,
        "profile": "single", "area": area, "code": code,
        "archive_rel": _archive_rel,
        "trace_canonical_hash": idx.get("canonical_hash") or "",
        "trace_total_transactions": int(idx.get("total") or len(txs)),
        "transaction_count": len(txs), "receipt_count": len(receipts),
        "success_receipts": len(success_receipts), "failed_attempts": sum(1 for r in receipts if not r["success"]),
        "missing_raw_count": len(missing_raw), "missing_raw_txn_ids": missing_raw[:20],
        "required_success_fields": list(PR.REQUIRED_SUCCESS_FIELDS), "required_error_fields": list(PR.REQUIRED_ERROR_FIELDS),
        "calendar_provenance": cal_prov, "domains": domains,
        "coverage": {
            "p1a_complete": p1a_complete,
            "all_report_inputs_covered": p1a_complete,
            "all_report_inputs_covered_by_live_or_static_raw": p1a_complete,
            "missing_requirements": req_errors[:50],
            "note": "single profile raw receipts: sliced fundamental/fs/tracking/universe list/meta/scheme + official calendar source pages + static calendar hash; failures retained. 经用户持续授权的通用历史留档复用来源以 evidence_grade=historical_archive_reuse_authorized / reused=true / fresh=false 单独标记，可重复使用、不消费、不过期，不是本轮新抓取。",
        },
        "receipts": receipts,
        "transport_note": "HTTP: lixinger index endpoints + official index scheme + official calendar sources; static official calendar is hash-bound local derivative (not HTTP); official calendar source reuse is continuously authorized historical archive reuse (repeatable, not consumed, not a fresh HTTP fetch this run).",
    }
    ledger["canonical_payload_sha256"] = _sha(PR._canonical_bytes(ledger))
    _write(out_dir / RAW_NAME, PR._canonical_bytes(ledger) + b"\n")
    am = PR.build_archive_manifest(ledger, trace_dir)
    _write(out_dir / PR.ARCHIVE_MANIFEST_NAME, PR._canonical_bytes(am) + b"\n")
    return ledger


def verify_single_ledger(root: pathlib.Path, ledger: dict[str, Any], normalized: dict[str, Any] | None,
                         *, area: str | None = None, code: str | None = None,
                         day: str | None = None) -> list[str]:
    """独立 strict single 校验：通用校验 + 重算坐标/域/key/覆盖/最少切片/normalized 绑定。"""
    root = pathlib.Path(root)
    if not isinstance(ledger, dict):
        return ["ledger_not_object"]
    try:
        bad: list[str] = list(PR.verify_ledger(root, ledger, normalized))
    except Exception as exc:  # noqa: BLE001
        return [f"generic_verify_exception:{type(exc).__name__}:{exc}"]
    if ledger.get("profile") != "single":
        bad.append("single_profile_mismatch")
    la, lc, ld = ledger.get("area"), ledger.get("code"), ledger.get("day")
    if not isinstance(la, str) or not _AREA_RE.fullmatch(la):
        bad.append("single_area_invalid")
    if (not isinstance(lc, str) or not _CODE_RE.fullmatch(lc)
            or lc in (".", "..") or lc.endswith(".") or len(lc) > 64):
        bad.append("single_code_invalid")
    if not isinstance(ld, str) or not _DAY_RE.fullmatch(ld):
        bad.append("single_day_invalid")
    else:
        try:
            dt.date(int(ld[:4]), int(ld[4:6]), int(ld[6:]))
        except ValueError:
            bad.append("single_day_invalid")
    if bad and (not isinstance(la, str) or not isinstance(lc, str) or not isinstance(ld, str)):
        return bad
    la, lc, ld = str(la), str(lc), str(ld)
    if area is not None and la != str(area):
        bad.append("single_area_coord_mismatch")
    if code is not None and lc != str(code):
        bad.append("single_code_coord_mismatch")
    if day is not None and ld != str(day):
        bad.append("single_day_coord_mismatch")
    receipts_raw = ledger.get("receipts") if isinstance(ledger.get("receipts"), list) else []
    receipts: list[dict[str, Any]] = []
    _cal_prov = ledger.get("calendar_provenance")
    _role_by_sha = _calendar_role_map(_cal_prov)
    _role_by_url = _calendar_url_role_map(_cal_prov)
    for r in receipts_raw:
        if not isinstance(r, dict):
            continue
        dom, key, area_eff = _classify_receipt(r, la, lc, _role_by_sha, "", _role_by_url)
        if r.get("domain") != dom or r.get("input_key") != key:
            bad.append(f"receipt_domain_key_not_recomputed:{str(r.get('receipt_id') or '')}")
        if str(r.get("area") or "") != area_eff:
            bad.append(f"receipt_area_not_recomputed:{str(r.get('receipt_id') or '')}")
        rr = dict(r)
        rr["domain"], rr["input_key"], rr["area"] = dom, key, area_eff
        receipts.append(rr)
    domains = _compute_domains(receipts, la, lc, _cal_prov)
    declared = ledger.get("domains")
    if not isinstance(declared, dict):
        bad.append("single_domains_not_object")
    else:
        if set(declared) != set(domains):
            bad.append("single_domains_set_mismatch")
        for name, calc in domains.items():
            got = declared.get(name)
            if not isinstance(got, dict):
                continue
            for field in ("required", "covered", "missing_count", "missing", "success_receipts",
                          "failed_attempts", "required_keys", "observed_success_keys",
                          "observed_attempted_keys", "minimum_slices"):
                if got.get(field) != calc[field]:
                    bad.append(f"single_domain_{name}_{field}_not_recomputed")
    req_errors = _requirement_errors(receipts, la, lc, ledger.get("calendar_provenance"))
    bad.extend(f"single_requirement:{e}" for e in req_errors)
    cov = ledger.get("coverage") if isinstance(ledger.get("coverage"), dict) else {}
    if cov.get("p1a_complete") is not True:
        bad.append("single_p1a_not_complete")
    if cov.get("all_report_inputs_covered") is not True or cov.get("all_report_inputs_covered_by_live_or_static_raw") is not True:
        bad.append("single_all_inputs_not_marked_covered")
    if "missing_requirements" in cov and cov.get("missing_requirements") != req_errors[:50]:
        bad.append("single_missing_requirements_not_recomputed")
    expected_complete = bool(
        not req_errors and all(int(d.get("missing_count") or 0) == 0 for d in domains.values())
        and int(ledger.get("missing_raw_count") or 0) == 0
        and isinstance(ledger.get("calendar_provenance"), dict)
        and ledger["calendar_provenance"].get("verified") is True)
    if bool(cov.get("p1a_complete")) != expected_complete:
        bad.append("single_p1a_complete_not_recomputed")
    if declared != domains:
        bad.append("single_domains_not_exact_recompute")
    # v497：原始回执自足。静态日历逐字节绑定到仓库文件；旧报告若仍带
    # normalized_receipts_sha256 且调用方传入旧账本，才做只读兼容校验。
    cal_rows = [r for r in receipts if r.get("domain") == "official_calendar_static"
                and r.get("success") is True]
    try:
        cal_actual = _sha((root / "market_calendar.json").read_bytes())
    except OSError:
        cal_actual = ""
    if not (cal_rows and cal_actual
            and cal_rows[0].get("raw_response_sha256") == cal_actual):
        bad.append("calendar_static_not_self_bound")
    if ledger.get("normalized_receipts_sha256"):
        bad.extend(_normalized_errors(normalized, ledger, receipts, la, lc, ld))
    # v470 M3：single 也闭合 trace 自报 canonical hash/条数，不只比 ledger↔自报字段。
    tdir = PR.resolve_archive_dir(root, ledger.get("archive_rel"))
    if tdir is None:
        bad.append("single_trace_archive_unavailable")
    else:
        try:
            bad.extend(PR.verify_trace_canonical(tdir, ledger))
        except Exception as exc:  # noqa: BLE001
            bad.append(f"single_trace_verify_exception:{type(exc).__name__}:{exc}")
    # 去重但保持顺序，便于单测定位
    return list(dict.fromkeys(str(x) for x in bad))
