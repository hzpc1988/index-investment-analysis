# -*- coding: utf-8 -*-
"""P1a-raw：逐请求真实 HTTP 事务 → 原始回执账本与覆盖门禁（v464）。

只认 trace 中实际收到的 wire bytes；HTTPError/URLError 也登记为失败尝试，不冒充成功。
v497：本模块是唯一回执账本；旧规范化 source_receipts 层已删除。

v465 起 ``build`` 额外写同目录 ``p1a_raw_archive_manifest.json``（不内嵌 raw body）：

* ``archive_rel`` 与 ``p1a_raw_receipts.json`` 一致，并以 ``archive_rel`` 为基准解析
  每个 receipt 的 ``raw_response_path``；
* ``entries`` 为每个 receipt 的 raw 文件记录存盘字节的 sha256（以 ``raw_stored_sha256``
  为准；静态日历等缺该字段时回退 ``raw_response_sha256``）与 ``bytes``（实际落盘大小），
  并按 ``(raw_response_path, sha256, bytes)`` 升序排序；
* ``merkle_root`` 按排序后的 ``(raw_response_path, sha256)`` 叶计算：

    leaf = sha256(canonical_json(["iia-p1a-raw-leaf/1", raw_response_path, sha256_hex]))
    node = sha256(canonical_json(["iia-p1a-raw-node/1", left_hex, right_hex]))

  奇数层末尾节点原样晋级（不复制），空树根为 sha256(b"")；
* ``canonical_payload_sha256`` 是去掉该字段后的规范 JSON（键排序、UTF-8、紧凑分隔符）
  的 sha256；manifest 以 ``ledger_canonical_payload_sha256`` 绑定
  ``p1a_raw_receipts.json`` 的 ``canonical_payload_sha256``，并绑定 trace canonical hash
  与 transaction/receipt 计数。

独立校验入口为 ``verify_archive_manifest(root, ledger, manifest)``；审计器在
VERSION>=465 时强制要求该 manifest 且必须作为受管工件进入 generation manifest/seal。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import shutil
import stat
from typing import Any, Iterable, Mapping

import report_contract as C

SCHEMA = "iia-p1a-raw-receipts/1"
TRACE_SCHEMA = "iia-p1a-http-trace/1"
CANON_VERSION = "iia-p1a-raw-canonical/1"
ARCHIVE_DIRNAME = ".iia_traces"
ARCHIVE_MANIFEST_NAME = "p1a_raw_archive_manifest.json"
ARCHIVE_SCHEMA = "iia-p1a-raw-archive-manifest/1"
ARCHIVE_MERKLE_ALGORITHM = "iia-p1a-raw-merkle/1"
ARCHIVE_MERKLE_LEAF_DOMAIN = "iia-p1a-raw-leaf/1"
ARCHIVE_MERKLE_NODE_DOMAIN = "iia-p1a-raw-node/1"

REQUIRED_SUCCESS_FIELDS = (
    "receipt_id", "domain", "input_key", "source", "endpoint", "method",
    "request_fingerprint_sha256", "request_params_redacted", "as_of", "data_date",
    "fetch_started_at", "fetch_ended_at", "http_status", "business_status",
    "attempt_index", "rate_limit_headers", "pagination_complete", "parser_version",
    "unit_currency", "raw_response_sha256", "raw_response_bytes", "raw_response_path",
    "canonical_payload_sha256", "canonicalization_version", "evidence_grade",
)
# 失败尝试至少应保留这些原始事实（http_status 可为 0=网络异常）
REQUIRED_ERROR_FIELDS = (
    "receipt_id", "domain", "input_key", "source", "endpoint", "method",
    "request_fingerprint_sha256", "request_params_redacted", "fetch_started_at",
    "fetch_ended_at", "http_status", "business_status", "attempt_index", "error_type",
    "parser_version", "evidence_grade",
)


def _sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_hash(v: Any) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _stored_sha256(receipt: dict[str, Any]) -> str:
    """存盘 raw 字节的 sha256：以 raw_stored_sha256 为准；缺该字段（静态日历）回退 raw_response_sha256。"""
    return str(receipt.get("raw_stored_sha256") or receipt.get("raw_response_sha256") or "")


def _valid_archive_rel(archive_rel: Any) -> bool:
    rel = str(archive_rel or "")
    return bool(rel) and ".." not in rel and not rel.startswith("/") and ":" not in rel


def _is_safe_raw_rel(rel: Any) -> bool:
    """raw_response_path 必须是归档目录内的规范 POSIX 相对路径。"""
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel or ":" in rel:
        return False
    parts = rel.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def _entry_sort_key(entry: dict[str, Any]) -> tuple[str, str, int]:
    return (str(entry.get("raw_response_path") or ""), str(entry.get("sha256") or ""),
            int(entry.get("bytes") or 0))


def resolve_archive_dir(root: pathlib.Path, archive_rel: Any) -> pathlib.Path | None:
    """定位 ledger.archive_rel 指向的 raw 归档目录。

    依次在 ``root`` 与最多 6 级父目录下查找（快照审计时归档仍在仓库根下），
    最后回退环境变量 ``IIA_P1A_TRACE_DIR``（运行期 trace 目录）。
    """
    rel = str(archive_rel or "")
    if not _valid_archive_rel(rel):
        return None
    root = pathlib.Path(root).resolve()
    for _base in [root, *list(root.parents)[:6]]:
        _cand = _base / rel
        if _cand.is_dir():
            return _cand
    _env = (os.environ.get("IIA_P1A_TRACE_DIR") or "").strip()
    if _env and pathlib.Path(_env).is_dir():
        return pathlib.Path(_env)
    return None


def archive_merkle_root(entries: Iterable[Mapping[str, Any]]) -> str:
    """按排序后的 ``(raw_response_path, sha256)`` 叶重算 Merkle root（算法见模块 docstring）。"""
    leaves = sorted(
        [(str(e.get("raw_response_path") or ""), str(e.get("sha256") or "")) for e in entries],
        key=lambda x: (x[0], x[1]))
    if not leaves:
        return _sha_bytes(b"")
    level = [_sha_bytes(_canonical_bytes([ARCHIVE_MERKLE_LEAF_DOMAIN, path, sha]))
             for path, sha in leaves]
    while len(level) > 1:
        nxt = [_sha_bytes(_canonical_bytes([ARCHIVE_MERKLE_NODE_DOMAIN, level[i], level[i + 1]]))
               for i in range(0, len(level) - 1, 2)]
        if len(level) % 2:
            nxt.append(level[-1])
        level = nxt
    return level[0]


def normalize_trace_archive(root: pathlib.Path, trace_dir: pathlib.Path
                            ) -> tuple[pathlib.Path, str]:
    """v470：让 ledger.archive_rel 相对 root 可解析，封存快照自包含。

    trace 在仓库内则保留其 root 相对路径；在仓库外（合法显式
    IIA_P1A_TRACE_DIR）则先复制到 ``<root>/.iia_traces/<name>-<hash8>``，
    使审计不依赖环境变量或外部目录。返回 (可读取的 trace_dir, archive_rel)。
    """
    root = pathlib.Path(root).resolve()
    td = pathlib.Path(trace_dir).resolve()
    if not td.is_dir():
        raise FileNotFoundError(f"trace_dir 不存在：{td}")
    try:
        rel = td.relative_to(root)
        if not rel.parts or ".." in rel.parts or rel.parts[0] == ARCHIVE_DIRNAME:
            if not rel.parts:
                raise ValueError("trace_dir 不能等于 root")
            return td, rel.as_posix()
        if rel.parts:
            return td, rel.as_posix()
    except ValueError:
        pass
    tag = hashlib.sha256(str(td).encode("utf-8")).hexdigest()[:10]
    dest = root / ARCHIVE_DIRNAME / f"{td.name}-{tag}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(td, dest, dirs_exist_ok=True)
    return dest, f"{ARCHIVE_DIRNAME}/{dest.name}"


def build_archive_manifest(ledger: dict[str, Any], archive_dir: pathlib.Path) -> dict[str, Any]:
    """由已封口的 ledger 与落盘 raw 文件构建 p1a_raw_archive_manifest（纯函数，不写文件）。

    每个 receipt 的 ``raw_response_path`` 必须存在且为归档内文件；缺失时抛
    ``FileNotFoundError``，路径/哈希非法时抛 ``ValueError``（build 因此不能写出
    不自洽的清单）。返回对象含 ``canonical_payload_sha256``，写出时再补末尾换行。
    """
    archive = pathlib.Path(archive_dir)
    receipts = ledger.get("receipts") if isinstance(ledger.get("receipts"), list) else []
    entries: list[dict[str, Any]] = []
    unarchived: list[str] = []
    for r in receipts:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("receipt_id") or "")
        rel = r.get("raw_response_path")
        if not isinstance(rel, str) or not rel:
            unarchived.append(rid)
            continue
        if not _is_safe_raw_rel(rel):
            raise ValueError(f"raw_response_path 非法：{rel!r}")
        sha = _stored_sha256(r)
        if not _is_hash(sha):
            raise ValueError(f"receipt raw hash 非法：{rid}")
        rp = archive.joinpath(*rel.split("/"))
        if not rp.is_file():
            raise FileNotFoundError(f"raw 文件缺失：{rel}")
        entries.append({"raw_response_path": rel, "sha256": sha, "bytes": rp.stat().st_size})
    entries.sort(key=_entry_sort_key)
    merkle_root = archive_merkle_root(entries)
    manifest: dict[str, Any] = {
        "schema": ARCHIVE_SCHEMA,
        "archive_rel": str(ledger.get("archive_rel") or ""),
        "day": ledger.get("day"),
        "hash_alg": "sha256",
        "merkle": {
            "algorithm": ARCHIVE_MERKLE_ALGORITHM,
            "root": merkle_root,
            "leaf_count": len(entries),
            "ordering": "entries sorted by (raw_response_path, sha256, bytes) ascending; leaves take (raw_response_path, sha256) in that order",
            "leaf": "sha256(canonical_json(['iia-p1a-raw-leaf/1', raw_response_path, stored_sha256_hex]))",
            "node": "sha256(canonical_json(['iia-p1a-raw-node/1', left_hex, right_hex]))",
            "odd": "unpaired last node promoted unchanged",
            "empty": "sha256(empty bytes)",
        },
        "merkle_root": merkle_root,
        "entries": entries,
        "entry_count": len(entries),
        "unarchived_receipt_ids": unarchived,
        "ledger_canonical_payload_sha256": str(ledger.get("canonical_payload_sha256") or ""),
        "trace_canonical_hash": str(ledger.get("trace_canonical_hash") or ""),
        "transaction_count": ledger.get("transaction_count"),
        "receipt_count": ledger.get("receipt_count"),
    }
    manifest["canonical_payload_sha256"] = _sha_bytes(_canonical_bytes(
        {k: v for k, v in manifest.items() if k != "canonical_payload_sha256"}))
    return manifest


def verify_archive_manifest(root: pathlib.Path, ledger: dict[str, Any], manifest: dict[str, Any],
                            archive_dir: pathlib.Path | None = None) -> list[str]:
    """独立校验 archive manifest：canonical hash、ledger/trace 绑定、逐 raw 文件存在与哈希、
    Merkle root 从 ledger receipt raw hash 重算。返回错误码列表（空=通过）。

    仅凭 ledger 与 manifest 即可重算 Merkle root（叶只含路径+存盘哈希）；``bytes`` 用磁盘
    实际文件大小与 manifest 逐项核对。VERSION>=465 时 report_audit 强制调用。
    """
    root = pathlib.Path(root).resolve()
    bad: list[str] = []
    if not isinstance(manifest, dict) or manifest.get("schema") != ARCHIVE_SCHEMA:
        return ["archive_manifest_schema_mismatch"]
    stored_m = manifest.get("canonical_payload_sha256")
    m_body = {k: v for k, v in manifest.items() if k != "canonical_payload_sha256"}
    if not _is_hash(stored_m) or _sha_bytes(_canonical_bytes(m_body)) != stored_m:
        bad.append("archive_manifest_canonical_hash_mismatch")
    if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
        return bad + ["ledger_schema_mismatch"]
    stored_l = ledger.get("canonical_payload_sha256")
    l_body = {k: v for k, v in ledger.items() if k != "canonical_payload_sha256"}
    l_calc = _sha_bytes(_canonical_bytes(l_body))
    if not _is_hash(stored_l) or l_calc != stored_l:
        bad.append("ledger_canonical_hash_mismatch")
    if manifest.get("ledger_canonical_payload_sha256") != stored_l or l_calc != stored_l:
        bad.append("archive_manifest_ledger_binding_mismatch")
    l_trace = ledger.get("trace_canonical_hash")
    m_trace = manifest.get("trace_canonical_hash")
    if not _is_hash(l_trace) or not _is_hash(m_trace) or m_trace != l_trace:
        bad.append("archive_manifest_trace_hash_mismatch")
    l_rel = ledger.get("archive_rel")
    if not _valid_archive_rel(l_rel) or manifest.get("archive_rel") != l_rel:
        bad.append("archive_manifest_archive_rel_mismatch")
    if manifest.get("hash_alg") != "sha256":
        bad.append("archive_manifest_hash_alg_mismatch")
    if manifest.get("day") != ledger.get("day"):
        bad.append("archive_manifest_day_mismatch")

    receipts = ledger.get("receipts") if isinstance(ledger.get("receipts"), list) else []
    expected_pairs: list[tuple[str, str]] = []
    expected_entries: list[dict[str, Any]] = []
    unarchived: list[str] = []
    raw_missing: list[str] = []
    raw_hash_bad: list[str] = []
    unsafe_paths: list[str] = []
    bad_hashes: list[str] = []
    if archive_dir is not None:
        archive = pathlib.Path(archive_dir)
    elif _valid_archive_rel(l_rel):
        # v470: archive resolution for verification is rooted in the audited
        # tree only. Never fall back to live IIA_P1A_TRACE_DIR: a deleted
        # archive must report archive_missing, not silently pass via env.
        _cand = pathlib.Path(root).resolve() / l_rel
        archive = _cand if _cand.is_dir() else None
    else:
        archive = None
    arch_ok = bool(archive is not None and archive.is_dir())
    if not arch_ok:
        bad.append("archive_missing")
    for r in receipts:
        if not isinstance(r, dict):
            bad.append("ledger_receipt_not_object")
            continue
        rid = str(r.get("receipt_id") or "")
        rel = r.get("raw_response_path")
        if not isinstance(rel, str) or not rel:
            unarchived.append(rid)
            continue
        if not _is_safe_raw_rel(rel):
            unsafe_paths.append(f"{rid}:{rel}")
            continue
        sha = _stored_sha256(r)
        if not _is_hash(sha):
            bad_hashes.append(rid)
            continue
        expected_pairs.append((rel, sha))
        if arch_ok:
            rp = archive.joinpath(*rel.split("/"))
            try:
                ok_file = rp.is_file() and not rp.is_symlink()
            except OSError:
                ok_file = False
            if not ok_file:
                raw_missing.append(rel)
                continue
            try:
                data = rp.read_bytes()
            except OSError:
                raw_missing.append(rel)
                continue
            if _sha_bytes(data) != sha:
                raw_hash_bad.append(rel)
            expected_entries.append({"raw_response_path": rel, "sha256": sha, "bytes": len(data)})
    if unsafe_paths:
        bad.extend(f"ledger_raw_path_unsafe:{x}" for x in unsafe_paths[:5])
        if len(unsafe_paths) > 5:
            bad.append(f"ledger_raw_path_unsafe_overflow:{len(unsafe_paths) - 5}")
    if bad_hashes:
        bad.extend(f"ledger_raw_hash_invalid:{x}" for x in bad_hashes[:5])
    if raw_missing:
        bad.extend(f"archive_raw_missing:{x}" for x in raw_missing[:10])
        if len(raw_missing) > 10:
            bad.append(f"archive_raw_missing_overflow:{len(raw_missing) - 10}")
    if raw_hash_bad:
        bad.extend(f"archive_raw_hash_mismatch:{x}" for x in raw_hash_bad[:10])
        if len(raw_hash_bad) > 10:
            bad.append(f"archive_raw_hash_mismatch_overflow:{len(raw_hash_bad) - 10}")

    m_rc, l_rc = manifest.get("receipt_count"), ledger.get("receipt_count")
    if not (_is_int(m_rc) and _is_int(l_rc) and m_rc == len(receipts) and l_rc == len(receipts)):
        bad.append("archive_manifest_receipt_count_mismatch")
    m_tc, l_tc = manifest.get("transaction_count"), ledger.get("transaction_count")
    if not (_is_int(m_tc) and _is_int(l_tc) and m_tc == l_tc):
        bad.append("archive_manifest_transaction_count_mismatch")
    if manifest.get("unarchived_receipt_ids") != unarchived:
        bad.append("archive_manifest_unarchived_list_mismatch")
    if unarchived:
        bad.append("archive_manifest_receipt_unarchived:" + ",".join(unarchived[:5])
                   + (f"...(+{len(unarchived) - 5})" if len(unarchived) > 5 else ""))

    raw_entries = manifest.get("entries")
    entries_ok = isinstance(raw_entries, list)
    entries: list[dict[str, Any]] = []
    if not entries_ok:
        bad.append("archive_manifest_entries_invalid")
    else:
        for i, e in enumerate(raw_entries):
            if (not isinstance(e, dict) or set(e.keys()) != {"raw_response_path", "sha256", "bytes"}
                    or not _is_safe_raw_rel(e.get("raw_response_path"))
                    or not _is_hash(e.get("sha256"))
                    or not _is_int(e.get("bytes")) or int(e["bytes"]) < 0):
                bad.append(f"archive_manifest_entry_invalid:{i}")
                entries_ok = False
                break
            entries.append({"raw_response_path": e["raw_response_path"], "sha256": e["sha256"],
                            "bytes": int(e["bytes"])})
        if entries_ok:
            if entries != sorted(entries, key=_entry_sort_key):
                bad.append("archive_manifest_entries_unsorted")
            if manifest.get("entry_count") != len(entries):
                bad.append("archive_manifest_entry_count_mismatch")
            m_pairs = sorted((e["raw_response_path"], e["sha256"]) for e in entries)
            if m_pairs != sorted(expected_pairs):
                bad.append("archive_manifest_entries_mismatch")
            elif arch_ok and not raw_missing and not unsafe_paths and not bad_hashes:
                if entries != sorted(expected_entries, key=_entry_sort_key):
                    bad.append("archive_manifest_entries_mismatch")

    m_merkle = manifest.get("merkle")
    if not isinstance(m_merkle, dict) or m_merkle.get("algorithm") != ARCHIVE_MERKLE_ALGORITHM:
        bad.append("archive_manifest_merkle_algorithm_mismatch")
    elif m_merkle.get("root") != manifest.get("merkle_root"):
        bad.append("archive_manifest_merkle_root_field_mismatch")
    if isinstance(m_merkle, dict) and m_merkle.get("leaf_count") != len(expected_pairs):
        bad.append("archive_manifest_leaf_count_mismatch")
    calc_root = archive_merkle_root([{"raw_response_path": p, "sha256": s} for p, s in expected_pairs])
    if manifest.get("merkle_root") != calc_root:
        bad.append("archive_manifest_merkle_root_mismatch")
    return bad


def verify_trace_canonical(trace_dir: Any, ledger: Mapping[str, Any]) -> list[str]:
    """v470 M3：独立重算 trace canonical hash / 事务数，核对 ledger 的自报值。

    ``ledger["trace_canonical_hash"]`` 原先直接抄 ``p1a_transactions.json`` 的
    ``canonical_hash``，而 ``verify_archive_manifest`` 只做 ledger↔manifest 自比，
    伪造 trace 索引不会被发现。这里改为：从索引的 ``transactions`` 列表（若在）
    与 ``transactions-*.jsonl``（若在）分别重算规范哈希并计数，均须等于 ledger；
    两者同时存在时还必须互相一致。索引里自报的 ``canonical_hash``/``total``
    也须等于重算值。返回错误码列表（空=通过）。
    """
    bad: list[str] = []
    if not isinstance(ledger, Mapping):
        return ["trace_ledger_not_object"]
    try:
        import p1a_trace as PT
    except Exception as exc:  # noqa: BLE001
        return [f"trace_verify_import_failed:{type(exc).__name__}"]
    tdir = pathlib.Path(trace_dir)
    expected = str(ledger.get("trace_canonical_hash") or "")
    if not _is_hash(expected):
        bad.append("trace_canonical_hash_missing")
    try:
        expected_count = int(ledger.get("transaction_count"))
    except Exception:  # noqa: BLE001
        expected_count = -1
    if expected_count <= 0:
        bad.append("trace_transaction_count_invalid")

    idx_path = tdir / "p1a_transactions.json"
    idx_obj: Any = None
    idx_rows: list[dict[str, Any]] | None = None
    idx_hash = ""
    if idx_path.is_file():
        try:
            idx_obj = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            bad.append("trace_index_unreadable")
        else:
            if isinstance(idx_obj, dict) and isinstance(idx_obj.get("transactions"), list) \
                    and all(isinstance(r, dict) for r in idx_obj["transactions"]):
                idx_rows = [dict(r) for r in idx_obj["transactions"]]
                idx_hash = PT._canonical_hash(idx_rows)
    if idx_rows is not None:
        if _is_hash(expected) and idx_hash != expected:
            bad.append("trace_canonical_hash_mismatch:index")
        if expected_count > 0 and len(idx_rows) != expected_count:
            bad.append("trace_transaction_count_mismatch:index")
        stated_hash = idx_obj.get("canonical_hash") if isinstance(idx_obj, dict) else None
        if isinstance(stated_hash, str) and stated_hash and stated_hash != idx_hash:
            bad.append("trace_index_canonical_field_mismatch")
        stated_total = idx_obj.get("total") if isinstance(idx_obj, dict) else None
        if isinstance(stated_total, int) and not isinstance(stated_total, bool) \
                and stated_total != len(idx_rows):
            bad.append("trace_index_total_mismatch")

    try:
        log_rows, malformed, log_files = PT._read_transaction_logs(tdir)
    except Exception:  # noqa: BLE001
        log_rows, malformed, log_files = [], [], []
        bad.append("trace_logs_unreadable")
    if malformed:
        bad.append("trace_logs_malformed")
    if log_files:
        log_rows = sorted(log_rows, key=PT._transaction_sort_key)
        log_hash = PT._canonical_hash(log_rows)
        if _is_hash(expected) and log_hash != expected:
            bad.append("trace_canonical_hash_mismatch:logs")
        if expected_count > 0 and len(log_rows) != expected_count:
            bad.append("trace_transaction_count_mismatch:logs")
        if idx_rows is not None and log_hash != idx_hash:
            bad.append("trace_index_logs_mismatch")
    elif idx_rows is None:
        bad.append("trace_transactions_unavailable")
    return bad


def _atomic_write(path: pathlib.Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{dt.datetime.now().strftime('%H%M%S%f')}.tmp")
    tmp.write_bytes(data)
    if path.exists():
        try:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
    tmp.replace(path)


def _read_trace(trace_dir: pathlib.Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    trace_dir = pathlib.Path(trace_dir)
    rows: dict[str, dict[str, Any]] = {}
    for p in sorted(trace_dir.glob("transactions-*.jsonl")):
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("txn_id"):
                rows[str(obj["txn_id"])] = obj
    txs = sorted(rows.values(), key=lambda x: (str(x.get("started_at") or x.get("ts_utc") or ""), str(x.get("txn_id") or "")))
    idx_path = trace_dir / "p1a_transactions.json"
    idx: dict[str, Any] = {}
    if idx_path.is_file():
        try:
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            idx = {}
    return txs, idx


def _area_from(text: str, fallback: str = "") -> str:
    m = re.search(r"/(?:api/)?(cn|hk|us)(?:/|$|\?)", str(text or ""))
    return m.group(1) if m else fallback


def _path_of(tx: dict[str, Any]) -> str:
    return str(tx.get("url_path") or tx.get("path") or tx.get("endpoint") or "")


def _classify(tx: dict[str, Any], etf_codes: set[str], index_areas: dict[str, set[str]]) -> tuple[str, str]:
    src = str(tx.get("source") or "")
    path = _path_of(tx)
    key = str(tx.get("input_key") or "")
    area = _area_from(path + " " + str(tx.get("endpoint") or ""))
    if not key:
        # 从常见 URL query / 路径尾部兜底
        m = re.search(r"(?:stockCode|code|indexCode|fundCode)=(\w+)", str(tx.get("endpoint") or tx.get("url") or ""))
        if m:
            key = m.group(1)
    if src.startswith("candidate_b"):
        return "candidate_b", f"{src}:{key or 'page'}"
    if path.endswith("/index/fundamental") or "/index/fundamental" in path:
        return "index_fundamental", f"{area}:{key}"
    if "/index/fs/" in path or re.search(r"/index/fs", path):
        return "index_fs", f"{area}:{key}"
    if "tracking-fund" in path:
        return "index_tracking", f"{area}:{key}"
    if "/fund/" in path:
        return "etf", key
    if path.endswith("/index") or re.search(r"/index$", path):
        return "universe", area or key or "list"
    if key in etf_codes:
        return "etf", key
    if key and (key in index_areas.get("all", set())):
        return "index_other", f"{area}:{key}"
    return "other", key or (area + ":" + path)


def _prepare_expected(root: pathlib.Path, out_dir: pathlib.Path, day: str) -> dict[str, Any]:
    rj = root / "reports_screen" / day / "results.json"
    results = json.loads(rj.read_text(encoding="utf-8")) if rj.is_file() else {}
    rows = [r for r in (results.get("rows") or []) if isinstance(r, dict)]
    etf_codes: set[str] = set()
    for row in rows:
        e = row.get("etf")
        if (isinstance(e, dict) and e.get("code")
                and e.get("lifecycle_disqualified") is not True
                and e.get("pruned") is not True
                and e.get("verification_state") != "not_evaluated"):
            etf_codes.add(str(e["code"]))
        for x in row.get("etfs") or []:
            if (isinstance(x, dict) and x.get("code")
                    and x.get("lifecycle_disqualified") is not True
                    and x.get("pruned") is not True
                    and x.get("verification_state") != "not_evaluated"):
                etf_codes.add(str(x["code"]))
    index_areas: dict[str, set[str]] = {"all": set()}
    fund_expected: set[str] = set()
    fs_expected: set[str] = set()
    tracking_expected: set[str] = set()
    universe_areas: set[str] = set()
    for row in rows:
        area, code = str(row.get("area") or ""), str(row.get("code") or "")
        if not area or not code:
            continue
        index_areas.setdefault(area, set()).add(code)
        index_areas["all"].add(code)
        universe_areas.add(area)
        fund_expected.add(f"{area}:{code}")
        if row.get("candidate_source_status"):
            tracking_expected.add(f"{area}:{code}")
        if isinstance(row.get("c6"), dict) and row.get("c6"):
            fs_expected.add(f"{area}:{code}")
    return {"results": results, "rows": rows, "etf_codes": etf_codes,
            "index_areas": index_areas, "index_fundamental": fund_expected,
            "index_fs": fs_expected, "index_tracking": tracking_expected,
            "universe": universe_areas}


def build(root: pathlib.Path, out_dir: pathlib.Path, day: str, trace_dir: pathlib.Path) -> dict[str, Any]:
    root, out_dir, trace_dir = pathlib.Path(root).resolve(), pathlib.Path(out_dir).resolve(), pathlib.Path(trace_dir).resolve()
    trace_dir, _archive_rel = normalize_trace_archive(root, trace_dir)
    txs, idx = _read_trace(trace_dir)
    exp = _prepare_expected(root, out_dir, day)
    prepared: list[dict[str, Any]] = []
    missing_raw: list[str] = []
    for tx in txs:
        raw_sha = str(tx.get("raw_response_sha256") or "")
        stored_sha = str(tx.get("raw_stored_sha256") or raw_sha)
        raw_path = str(tx.get("raw_path") or "")
        raw_b = trace_dir / raw_path if raw_path else None
        ok_raw = bool(raw_b and raw_b.is_file() and _is_hash(stored_sha)
                      and _sha_bytes(raw_b.read_bytes()) == stored_sha)
        if not ok_raw and (raw_sha or raw_path):
            missing_raw.append(str(tx.get("txn_id")))
        prepared.append({"tx": tx, "raw_sha": raw_sha if ok_raw else "", "raw_path": raw_path if ok_raw else "",
                         "raw_bytes": raw_b.stat().st_size if ok_raw and raw_b else 0,
                         "stored_sha": stored_sha if ok_raw else ""})
    receipts: list[dict[str, Any]] = []
    for item in prepared:
        tx = item["tx"]
        domain, key = _classify(tx, exp["etf_codes"], exp["index_areas"])
        src = str(tx.get("source") or "")
        http_status = tx.get("http_status")
        business = str(tx.get("business_status") or "")
        # 某些官方接口 JSON 自带 {"code":"<证券代码>"} 等业务字段，通用分类器会误当错误码；
        # 对已知结构在回执层按 HTTP200 + 可解析业务载荷纠正为 ok（原始记录的 business_status 仍保留）。
        if http_status == 200 and item["raw_sha"] and src in ("sse_eod",):
            try:
                _rb = (pathlib.Path(trace_dir) / item["raw_path"]).read_bytes()
                if _rb[:2] == b"\x1f\x8b":
                    import gzip as _gz
                    _rb = _gz.decompress(_rb)
                _jo = json.loads(_rb.decode("utf-8"))
                if isinstance(_jo, dict) and isinstance(_jo.get("kline"), list):
                    business = "ok"
            except Exception:  # noqa: BLE001
                pass
        _rp = tx.get("request_params_redacted")
        if _rp is None:
            _rp = {"payload_redacted": tx.get("request_payload_redacted"),
                   "query_redacted": tx.get("query_redacted") or ""}
        success = bool(item["raw_sha"] and isinstance(http_status, int) and 200 <= http_status < 300
                       and business in ("ok", "success", "no_data", "empty", "ok_empty", "ok_error_field"))
        # 部分接口 HTTP200 但业务 error 字段：以 recorder business_status 为准，非 ok 不算成功覆盖
        if business.startswith("error") or "http_" in business:
            success = False
        ev = "live_raw_http" if success else ("live_http_error_recorded" if item["raw_sha"] or http_status else "live_network_error_recorded")
        area = _area_from(_path_of(tx) + " " + str(tx.get("endpoint") or ""))
        rec: dict[str, Any] = {
            "receipt_id": str(tx.get("txn_id") or ""), "domain": domain, "input_key": key,
            "source": src, "endpoint": tx.get("endpoint") or _path_of(tx), "method": tx.get("method") or "GET",
            "request_fingerprint_sha256": tx.get("request_fingerprint_sha256") or "",
            "request_params_redacted": _rp,
            "as_of": str(tx.get("as_of") or day[:4] + "-" + day[4:6] + "-" + day[6:]),
            "data_date": str(tx.get("data_date") or day[:4] + "-" + day[4:6] + "-" + day[6:]),
            "fetch_started_at": tx.get("started_at") or tx.get("fetch_started_at") or "",
            "fetch_ended_at": tx.get("ended_at") or tx.get("fetch_ended_at") or "",
            "http_status": http_status, "business_status": business,
            "attempt_index": int(tx.get("attempt_index") or 1),
            "is_retry": bool(tx.get("is_retry")) or int(tx.get("attempt_index") or 1) > 1,
            "rate_limit_headers": tx.get("rate_limit_headers") if tx.get("rate_limit_headers") is not None else {},
            "pagination_complete": tx.get("pagination_complete", True),
            "parser_version": tx.get("parser_version") or "p1a-trace/1",
            "unit_currency": tx.get("unit_currency") or "",
            "raw_response_sha256": item["raw_sha"], "raw_response_bytes": int(tx.get("raw_response_bytes") or item["raw_bytes"] or 0),
            "raw_stored_sha256": item["stored_sha"], "raw_redacted": bool(tx.get("raw_redacted")),
            "raw_response_path": item["raw_path"],
            "canonical_payload_sha256": str(tx.get("canonical_payload_sha256") or tx.get("raw_decoded_sha256") or item["raw_sha"] or ""),
            "canonicalization_version": CANON_VERSION,
            "evidence_grade": ev, "area": area, "success": success, "is_retry_attempt": int(tx.get("attempt_index") or 1) > 1,
            "page": tx.get("page"), "error_type": tx.get("error_type") or "",
        }
        receipts.append(rec)
    # 官方日历：本地静态派生文件，不冒充 HTTP。复制到同代归档并绑定 normalized ledger 中对应回执。
    cal = root / "market_calendar.json"
    if cal.is_file():
        b = cal.read_bytes()
        sha = _sha_bytes(b)
        rawdir = trace_dir / "raw"; rawdir.mkdir(parents=True, exist_ok=True)
        cal_path = rawdir / f"static-calendar-{sha}.json"
        if not cal_path.exists():
            cal_path.write_bytes(b)
        receipts.append({
            "receipt_id": "static:official_calendar:cn", "domain": "official_calendar_static",
            "input_key": "cn", "source": "official_calendar_static_file", "endpoint": "file://market_calendar.json",
            "method": "FILE", "request_fingerprint_sha256": _sha_bytes(b"official_calendar:cn"),
            "request_params_redacted": {"path": "market_calendar.json"},
            "as_of": day[:4] + "-" + day[4:6] + "-" + day[6:], "data_date": day[:4] + "-" + day[4:6] + "-" + day[6:],
            "fetch_started_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "fetch_ended_at": dt.datetime.fromtimestamp(cal.stat().st_mtime, dt.timezone.utc).isoformat(),
            "http_status": 200, "business_status": "ok", "attempt_index": 1, "is_retry": False,
            "rate_limit_headers": {}, "pagination_complete": True, "parser_version": "official-calendar/1",
            "unit_currency": "", "raw_response_sha256": sha, "raw_response_bytes": len(b),
            "raw_response_path": f"raw/{cal_path.name}", "canonical_payload_sha256": sha,
            "canonicalization_version": CANON_VERSION, "evidence_grade": "static_official_file",
            "area": "cn", "success": True, "is_retry_attempt": False, "page": None, "error_type": "",
        })
    doms: dict[str, Any] = {}

    # v465：官方日历不再只是 static_file——真实抓取 3 个官方公告页面并做确定性重建/逐日比对。
    _cal_prov: dict[str, Any] = {"verified": False, "status": "report_missing", "failures": ["calendar_provenance_report.json missing"]}
    _cal_src_roles: list[str] = []
    _cal_rep_path = out_dir / "calendar_provenance_report.json"
    if _cal_rep_path.is_file():
        try:
            import calendar_provenance as _CP
            _cal_rep = json.loads(_cal_rep_path.read_text(encoding="utf-8"))
            _cv = _CP.verify_calendar_provenance(root / "market_calendar.json", _cal_rep_path, trace_dir=trace_dir)
            _cal_prov = {k: _cv.get(k) for k in ("verified", "status", "failures", "warnings", "difference_count")}
            _cal_prov["report_file_sha256"] = _sha_bytes(_cal_rep_path.read_bytes())
            _cal_prov["report_canonical_payload_sha256"] = _cal_rep.get("canonical_payload_sha256")
            _cal_prov["calendar_canonical_sha256"] = _cal_rep.get("calendar_canonical_sha256")
            _cal_prov["rule_version"] = _cal_rep.get("rule_version")
            _cal_prov["parser_version"] = _cal_rep.get("parser_version")
            _cal_prov["evidence"] = _cal_rep.get("evidence")
            _cal_prov["sources"] = [
                {"role": s.get("role"), "url": s.get("url"),
                 "raw_sha256": (s.get("fetch") or {}).get("raw_sha256"),
                 "http_status": (s.get("fetch") or {}).get("http_status"),
                 "ok": bool((s.get("fetch") or {}).get("ok")),
                 "reused": bool((s.get("fetch") or {}).get("reused")),
                 "failure_tolerated": bool(s.get("failure_tolerated"))}
                for s in (_cal_rep.get("sources") or [])
                if isinstance(s, dict) and s.get("optional") is not True]
            _cal_prov["optional_sources"] = _CP.public_optional_sources(_cal_rep)
            _cal_prov["tolerated_sources"] = _CP.public_tolerated_sources(_cal_rep)
            _cal_evidence = _cal_rep.get("evidence") or {}
            _cal_prov["declared_unavailable_official_sources"] = list(
                _cal_evidence.get("declared_unavailable_official_sources") or [])
            _cal_prov["configured_official_source_roles"] = list(
                _cal_evidence.get("configured_official_source_roles") or [])
            _cal_prov["tolerated_failure_roles"] = list(
                _cal_evidence.get("tolerated_failure_roles") or [])
            try:
                import historical_archive_reuse as _HAR
                _cal_prov["reused_sources"] = _HAR.public_reused_sources(_cal_rep)
                if _cv.get("verified") is True and _cal_prov["reused_sources"]:
                    _reuse_rows = _HAR.reused_calendar_receipts(
                        root, out_dir, trace_dir, _cal_rep, day=day,
                        parser_version=str(_cal_rep.get("parser_version") or "calendar-provenance/1"))
                    _have = {(str(r.get("raw_response_sha256") or ""), str(r.get("domain") or ""))
                             for r in receipts}
                    _added: list[str] = []
                    for _rr in _reuse_rows:
                        _key = (str(_rr.get("raw_response_sha256") or ""), str(_rr.get("domain") or ""))
                        if _key in _have:
                            continue
                        receipts.append(_rr)
                        _have.add(_key)
                        _added.append(str(_rr.get("receipt_id") or ""))
                    _cal_prov["reused_receipt_ids"] = _added
            except Exception as _reuse_exc:  # noqa: BLE001
                _cal_prov["verified"] = False
                _cal_prov.setdefault("failures", []).append(
                    f"reuse_receipt_build_failed:{type(_reuse_exc).__name__}: {_reuse_exc}")
            # 成功来源的 raw hash 映射（失败/空响应也带有空 body 的 sha256，不能拿它
            # 去归类其它网络失败事务）；失败尝试按 endpoint URL 精确匹配到官方来源。
            _src_map = {str(s.get("raw_sha256") or ""): str(s.get("role") or "")
                        for s in _cal_prov.get("sources", [])
                        if s.get("ok") is True and _is_hash(str(s.get("raw_sha256") or ""))}
            _url_map = {str(s.get("url") or "").strip().rstrip("/"): str(s.get("role") or "")
                        for s in _cal_prov.get("sources", []) if str(s.get("url") or "").strip()}
            for r in receipts:
                if r.get("domain") not in ("other", "unknown"):
                    continue
                _role = ""
                if r.get("success") is True and r.get("raw_response_sha256") in _src_map:
                    _role = _src_map[str(r["raw_response_sha256"])]
                else:
                    _ep = str(r.get("endpoint") or "").strip().rstrip("/")
                    if _ep in _url_map:
                        _role = _url_map[_ep]
                if _role:
                    r["domain"] = "official_calendar_source"
                    r["input_key"] = "cn:" + _role
                    r["evidence_grade"] = ("official_calendar_source_raw" if r.get("success") is True
                                           else "official_calendar_source_failed_attempt")
                    r["parser_version"] = str(_cal_rep.get("parser_version") or "calendar-provenance/1")
            _cal_src_roles = sorted({"cn:" + str(s.get("role") or "")
                                     for s in _cal_prov.get("sources", [])})
        except Exception as _cal_exc:  # noqa: BLE001
            _cal_prov = {"verified": False, "status": "exception",
                         "failures": [f"{type(_cal_exc).__name__}: {_cal_exc}"]}

    def _cov(name: str, expected: set[str], success_rows: list[dict[str, Any]]) -> None:
        got = {r["input_key"] for r in success_rows}
        missing = sorted(expected - got)
        doms[name] = {"required": len(expected), "covered": len(expected & got),
                      "missing": missing[:80], "missing_count": len(missing),
                      "success_receipts": len(success_rows),
                      "failed_attempts": sum(1 for r in receipts if r["domain"] == name and not r["success"])}

    # 通用持续授权历史留档复用：仅在本轮真实抓取后仍缺少、且精确命中白名单
    # raw SHA 的 candidate_b / etf 才补；本轮成功优先，旧留档不覆盖新回执。
    _hist_info: dict[str, Any] = {"used": False, "authorization_present": False}
    try:
        import historical_archive_reuse as _HAR
        _hist_added, _hist_info = _HAR.apply_authorized_receipt_reuse(
            root, out_dir, trace_dir, day, receipts, exp)
        if _hist_added:
            receipts.extend(_hist_added)
    except Exception as _hist_exc:  # noqa: BLE001
        _hist_info = {"used": False, "authorization_present": True,
                      "reason": f"exception:{type(_hist_exc).__name__}: {_hist_exc}"}

    success_receipts = [r for r in receipts if r["success"]]
    _cov("etf", exp["etf_codes"], [r for r in success_receipts if r["domain"] == "etf"])
    _cov("index_fundamental", exp["index_fundamental"], [r for r in success_receipts if r["domain"] == "index_fundamental"])
    _cov("index_fs", exp["index_fs"], [r for r in success_receipts if r["domain"] == "index_fs"])
    _cov("index_tracking", exp["index_tracking"], [r for r in success_receipts if r["domain"] == "index_tracking"])
    _cov("universe", exp["universe"], [r for r in success_receipts if r["domain"] == "universe"])
    # candidate B 原始响应哈希逐一与快照 raw_sha256 对齐（来自已刷新快照，不由账本自报）
    b_expected: set[str] = set()
    b_path = root / "cache" / "candidate_b" / "cn.json"
    if b_path.is_file():
        try:
            bo = json.loads(b_path.read_text(encoding="utf-8"))
            rs = bo.get("raw_sha256") or {}
            if isinstance(rs.get("sse_fund_list"), str):
                b_expected.add(rs["sse_fund_list"])
            for k in ("szse_fund_etf_pages", "szse_fund_list_pages", "szse_fund_list"):
                v = rs.get(k)
                if isinstance(v, list):
                    b_expected.update(str(x) for x in v if _is_hash(str(x)))
            if isinstance(rs.get("csindex_query_by_index_code"), dict):
                b_expected.update(str(x) for x in rs["csindex_query_by_index_code"].values() if _is_hash(str(x)))
        except Exception:  # noqa: BLE001
            pass
    b_receipts = [r for r in success_receipts if r["domain"] == "candidate_b"]
    b_got = {str(r["raw_response_sha256"]) for r in b_receipts if _is_hash(str(r["raw_response_sha256"]))}
    # gzip 等场景用 canonical/decoded hash 兜底
    b_got |= {str(r["canonical_payload_sha256"]) for r in b_receipts if _is_hash(str(r["canonical_payload_sha256"]))}
    b_missing = sorted(b_expected - b_got)
    doms["candidate_b"] = {"required": len(b_expected), "covered": len(b_expected & b_got),
                           "missing": b_missing[:20], "missing_count": len(b_missing),
                           "success_receipts": len(b_receipts),
                           "failed_attempts": sum(1 for r in receipts if r["domain"] == "candidate_b" and not r["success"])}
    cal_rows = [r for r in success_receipts if r["domain"] == "official_calendar_static"]
    _cov("official_calendar_static", {"cn"}, cal_rows)
    _cal_src_rows = [r for r in success_receipts if r["domain"] == "official_calendar_source"]
    _cal_all_rows = [r for r in receipts if r["domain"] == "official_calendar_source"]
    _cal_success_keys = {str(r.get("input_key") or "") for r in _cal_src_rows}
    _cal_attempted_keys = {str(r.get("input_key") or "") for r in _cal_all_rows}
    _cal_core_keys = {"cn:" + str(s.get("role") or "") for s in _cal_prov.get("sources", [])
                      if s.get("failure_tolerated") is not True}
    _cal_tolerated_keys = {"cn:" + str(s.get("role") or "") for s in _cal_prov.get("sources", [])
                           if s.get("failure_tolerated") is True}
    _cal_required_keys = _cal_core_keys | _cal_tolerated_keys
    _cal_covered_keys = ((_cal_core_keys & _cal_success_keys)
                         | (_cal_tolerated_keys & _cal_attempted_keys))
    _cal_missing = sorted(_cal_required_keys - _cal_covered_keys)
    doms["official_calendar_source"] = {
        "required": len(_cal_required_keys), "covered": len(_cal_covered_keys),
        "missing": _cal_missing[:80], "missing_count": len(_cal_missing),
        "success_receipts": len(_cal_src_rows),
        "failed_attempts": sum(1 for r in _cal_all_rows if not r["success"]),
        "required_keys": sorted(_cal_required_keys),
        "success_roles": sorted(_cal_success_keys & _cal_required_keys),
        "attempted_roles": sorted(_cal_attempted_keys & _cal_required_keys),
        "tolerated_failure_roles": sorted(_cal_tolerated_keys),
    }
    doms["official_calendar_source"]["provenance_verified"] = bool(_cal_prov.get("verified"))
    doms["official_calendar_source"]["failures"] = (_cal_prov.get("failures") or [])[:10]
    # v497：原始回执自足。静态日历绑定直接核对仓库静态官方日历文件与原始
    # 回执记录的哈希，不再依赖规范化回执账本。
    cal_bound = bool(
        cal_rows and cal.is_file()
        and _sha_bytes(cal.read_bytes()) == cal_rows[0].get("raw_response_sha256"))
    doms["official_calendar_static"]["self_bound"] = cal_bound
    total_missing = sum(d["missing_count"] for d in doms.values())
    try:
        _ver_text = (root / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        _ver_text = ""
    # v470 B2：VERSION>=465（或 VERSION 缺失/非法，按最严门禁）必须把已验证的日历
    # provenance 并入 p1a_complete；报告缺失/verified=false 时 p1a_complete 必为 False。
    _root_ver = C.gate_version({"version": _ver_text})
    _cal_required = _root_ver >= 465
    _cal_ok = (not _cal_required) or (
        _cal_prov.get("verified") is True and len(_cal_src_roles) >= 1
        and doms["official_calendar_source"].get("missing_count") == 0
        and doms["official_calendar_source"].get("covered") == doms["official_calendar_source"].get("required"))
    p1a_complete = bool(total_missing == 0 and not missing_raw and cal_bound and receipts and b_expected
                        and _cal_ok)
    ledger: dict[str, Any] = {
        "schema": SCHEMA, "receipt_kind": "p1a-live-http-raw-receipts (wire bytes archived)",
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "day": day,
        "archive_rel": _archive_rel,
        "trace_canonical_hash": idx.get("canonical_hash") or "",
        "trace_total_transactions": int(idx.get("total") or len(txs)),
        "transaction_count": len(txs), "receipt_count": len(receipts),
        "success_receipts": len(success_receipts),
        "failed_attempts": sum(1 for r in receipts if not r["success"]),
        "missing_raw_count": len(missing_raw), "missing_raw_txn_ids": missing_raw[:20],
        "required_success_fields": list(REQUIRED_SUCCESS_FIELDS),
        "required_error_fields": list(REQUIRED_ERROR_FIELDS),
        "calendar_provenance": _cal_prov,
        "domains": doms,
        **({"historical_archive_reuse": _hist_info} if _hist_info.get("authorization_present") else {}),
        "coverage": {"p1a_complete": p1a_complete,
                     "all_report_inputs_covered": p1a_complete,
                     "all_report_inputs_covered_by_live_or_static_raw": p1a_complete,
                     "note": "原始 HTTP 逐请求回执；未成功的尝试也保留为失败事务。官方日历为本地静态官方派生文件（非 HTTP），明示 transport=static_file。经用户持续授权的通用历史留档复用来源以 evidence_grade=historical_archive_reuse_authorized / reused=true / fresh=false 单独标记，可重复使用、不消费、不过期，不是本轮新抓取。"},
        "receipts": receipts,
        "transport_note": "HTTP: lixinger/tencent/exchange/eastmoney/candidate_b；official_calendar_static: local derivative of official notices, hash-bound；official_calendar_source: 本轮 HTTP 或经持续通用授权并逐条复核原始字节哈希/历史成功状态的留档复用（非本轮新抓取）",
    }
    ledger["canonical_payload_sha256"] = _sha_bytes(_canonical_bytes(ledger))
    _atomic_write(out_dir / "p1a_raw_receipts.json", _canonical_bytes(ledger) + b"\n")
    archive_manifest = build_archive_manifest(ledger, trace_dir)
    _atomic_write(out_dir / ARCHIVE_MANIFEST_NAME, _canonical_bytes(archive_manifest) + b"\n")
    return ledger


def verify_ledger(root: pathlib.Path, ledger: dict[str, Any], normalized_ledger: dict[str, Any] | None = None) -> list[str]:
    root = pathlib.Path(root).resolve()
    bad: list[str] = []
    if not isinstance(ledger, dict) or ledger.get("schema") != SCHEMA:
        return ["schema_mismatch"]
    stored = ledger.get("canonical_payload_sha256")
    body = {k: v for k, v in ledger.items() if k != "canonical_payload_sha256"}
    if not _is_hash(stored) or _sha_bytes(_canonical_bytes(body)) != stored:
        bad.append("canonical_hash_mismatch")
    receipts = ledger.get("receipts") if isinstance(ledger.get("receipts"), list) else []
    if not receipts:
        bad.append("receipts_empty")
    archive_rel = str(ledger.get("archive_rel") or "")
    if not _valid_archive_rel(archive_rel):
        bad.append("archive_rel_invalid")
        arch = None
    else:
        arch = resolve_archive_dir(root, archive_rel)
        if arch is None:
            bad.append("archive_missing")
    seen_ids: set[str] = set()
    for r in receipts:
        if not isinstance(r, dict):
            bad.append("receipt_not_object"); continue
        rid = str(r.get("receipt_id") or "")
        if not rid or rid in seen_ids:
            bad.append(f"receipt_id_missing_or_duplicate:{rid}")
        seen_ids.add(rid)
        success = bool(r.get("success"))
        need = REQUIRED_SUCCESS_FIELDS if success else REQUIRED_ERROR_FIELDS
        miss = [k for k in need if k not in r or (k not in ("rate_limit_headers", "pagination_complete", "unit_currency", "http_status")
                                                    and r.get(k) in (None, "", [], {}))]
        if miss:
            bad.append(f"receipt_field_missing:{rid}:{miss[:3]}")
        if success:
            for hk in ("request_fingerprint_sha256", "raw_response_sha256", "canonical_payload_sha256"):
                if not _is_hash(r.get(hk)):
                    bad.append(f"receipt_hash_invalid:{rid}:{hk}")
            if r.get("business_status") not in ("ok", "success", "no_data", "empty", "ok_empty"):
                bad.append(f"receipt_success_status_invalid:{rid}")
            if not (isinstance(r.get("http_status"), int) and 200 <= r["http_status"] < 300):
                bad.append(f"receipt_success_http_invalid:{rid}")
            if r.get("reused") is True or r.get("evidence_grade") == "historical_archive_reuse_authorized":
                try:
                    import historical_archive_reuse as _HAR
                    bad.extend(_HAR.verify_receipt_record(r))
                except Exception as exc:  # noqa: BLE001
                    bad.append(f"reuse_receipt_verify_exception:{rid}:{type(exc).__name__}")
            if arch is not None:
                rel = str(r.get("raw_response_path") or "")
                rp = arch / rel
                if not rel or ".." in rel or not rp.is_file():
                    bad.append(f"raw_body_missing:{rid}")
                elif _sha_bytes(rp.read_bytes()) != str(r.get("raw_stored_sha256") or r.get("raw_response_sha256")):
                    bad.append(f"raw_body_hash_mismatch:{rid}")
    # 原始字节回执不能出现 token 明文（key 形式）
    for r in receipts[:]:
        txt = json.dumps(r.get("request_params_redacted"), ensure_ascii=False)
        if re.search(r'"token"\s*:\s*"[A-Za-z0-9._-]{12,}"', txt):
            bad.append(f"token_leak_in_request:{r.get('receipt_id')}")
    cov = ledger.get("coverage") if isinstance(ledger.get("coverage"), dict) else {}
    doms = ledger.get("domains") if isinstance(ledger.get("domains"), dict) else {}
    for name, d in doms.items():
        if not isinstance(d, dict):
            bad.append(f"domain_invalid:{name}"); continue
        _req = int(d["required"]) if d.get("required") is not None else -1
        _cov = int(d.get("covered") or 0)
        if _req < 0 or _cov != _req or int(d.get("missing_count") or 0) != 0:
            bad.append(f"domain_incomplete:{name}")
    if not cov.get("p1a_complete") or not cov.get("all_report_inputs_covered"):
        bad.append("p1a_not_complete")
    # 静态官方日历必须由原始回执自身绑定到仓库实际文件；旧报告若仍带
    # normalized_receipts_sha256 字段且调用方传入旧账本，只做只读兼容校验。
    cal_rows_v = [r for r in receipts if isinstance(r, dict)
                  and r.get("domain") == "official_calendar_static" and r.get("success") is True]
    try:
        _cal_actual = _sha_bytes((root / "market_calendar.json").read_bytes())
    except OSError:
        _cal_actual = ""
    if not (cal_rows_v and _cal_actual
            and cal_rows_v[0].get("raw_response_sha256") == _cal_actual):
        bad.append("calendar_static_not_self_bound")
    if ledger.get("normalized_receipts_sha256"):
        if not isinstance(normalized_ledger, dict):
            bad.append("normalized_ledger_missing")
        else:
            sr_hash = hashlib.sha256(_canonical_bytes(normalized_ledger)).hexdigest()
            if sr_hash != ledger.get("normalized_receipts_sha256"):
                bad.append("normalized_ledger_hash_mismatch")
            cal_ok = any(isinstance(r, dict) and r.get("domain") == "official_calendar"
                         for r in (normalized_ledger.get("receipts") or []))
            if not cal_ok:
                bad.append("normalized_calendar_receipt_missing")
    if not _is_hash(str(ledger.get("trace_canonical_hash") or "")):
        bad.append("trace_canonical_hash_missing")
    if int(ledger.get("transaction_count") or 0) <= 0:
        bad.append("transactions_empty")
    return bad
