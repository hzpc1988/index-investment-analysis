# -*- coding: utf-8 -*-
"""v3.0 锚适配协议的纯本地账本实现。

本模块只实现 ``local_ledger`` 适配器：一份只追加的 JSONL 锚账本，支持
``issued`` / ``superseded`` / ``revoked`` 三种事件，并用 ``anchor_seq`` 串行化。
它用于本机防误回滚、防重复签发和证明“某份 seal 曾经被本机登记为哪一代”，
**不是合格的外部可信锚**。没有外部可信锚时，任何校验结论都只能是
``anchor_state="unanchored"``；不得据此宣称已防同权恶意重写或整包回滚。

数据模型（每行一个规范记录）::

    schema, anchor_seq, release_id, report_key, generation_id,
    seal_sha256, state, replaces_seal_sha256, at, reason, anchor_level

- 初次或撤销后的重新签发：写一条 ``state=issued``。
- 用新一代替代旧一代：同一 ``release_id`` 下连续写两条、只做一次 ``write``：
  新代 ``state=issued, replaces_seal_sha256=旧seal``，以及旧代
  ``state=superseded`` 回执。旧行不被改写。
- 撤销：追加 ``state=revoked``，指向当前代；旧 seal 文件不动。
- ``current(report_key)`` 只回放账本：返回当前有效的 issued 记录；撤销后为
  ``None``。验证旧 receipt 时，回滚、替代、撤销均以账本为准，不以旧的本地
  seal 文件自证当前。

公开模块函数（均为本地账本操作）：

``record_issue(ledger, report_key, generation_id, seal_sha256=None, ...)``
``record_supersede(ledger, report_key, generation_id, seal_sha256=None, ...)``
``record_revoke(ledger, report_key, generation_id=None, ...)``
``current(report_key, ledger=None)``
``verify_record(record_path, seal_path, ledger=DEFAULT_LEDGER)``

也可以绑定路径使用 ``LocalAnchorLedger(path)``（别名 ``LocalAnchorAdapter``）。
所有函数只使用标准库。

注意：旧版 ``report_seal.py`` 直接追加到 ``ledger.jsonl`` 的引导记录不含本协议
字段，不是本模块的规范记录；默认使用独立的新文件 ``v3_ledger.jsonl``，不改写、
不混读旧引导账本，也不把旧行静默补成“已验证”历史。
"""
from __future__ import annotations

import contextlib
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import pathlib
import re
import threading
import time
from typing import Any, Iterator, Mapping
import uuid


BASE = pathlib.Path(__file__).resolve().parent
DEFAULT_LEDGER = BASE / "cache" / "report_anchor" / "v3_ledger.jsonl"

SCHEMA = "iia-anchor-record/1"
SCHEMA_VERSION = SCHEMA
LOCAL_LEDGER_LEVEL = "local_ledger"
ANCHOR_LEVEL = LOCAL_LEDGER_LEVEL
ANCHOR_STATE_UNANCHORED = "unanchored"
LOCAL_LEDGER_LIMITATION = (
    "local_ledger 只是本机防误回滚/防重复的追加账本，不是合格外部可信锚；"
    "只能在账本自身未被截断或回滚的前提下拒绝旧 receipt。无外部可信锚时 "
    "anchor_state 只能标 unanchored，不能宣称已防同权恶意重写或整包回滚。"
)

STATE_ISSUED = "issued"
STATE_SUPERSEDED = "superseded"
STATE_REVOKED = "revoked"
STATES = (STATE_ISSUED, STATE_SUPERSEDED, STATE_REVOKED)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


class AnchorError(Exception):
    """锚账本/记录错误的基类。"""


class AnchorValidationError(AnchorError, ValueError):
    """调用参数或 seal 文件不符合规范。"""


class AnchorLedgerError(AnchorError):
    """账本缺失、损坏、非单调或状态机不合法。"""


class AnchorConflictError(AnchorError):
    """请求与账本当前状态冲突（如无当前代却要求替代）。"""


class AnchorDuplicateError(AnchorConflictError):
    """重复的代数、seal、release 或重复签发/撤销。"""


class AnchorNotFound(AnchorError):
    """指定的 report_key/generation 不存在。"""


class AnchorVerification(dict):
    """``verify_record`` 的结构化结果；真值等价于 ``result["ok"]``。

    仍是普通 dict（可 JSON 序列化/按下标取值），但避免调用方把非空失败结果误判为
    真。注意 ``ok=True`` 仅代表本地账本一致，``anchor_state`` 仍是 ``unanchored``。
    """

    def __bool__(self) -> bool:
        return bool(self.get("ok"))

    @property
    def ok(self) -> bool:
        return bool(self.get("ok"))

    @property
    def errors(self) -> list[str]:
        return list(self.get("errors") or [])

    @property
    def anchor_state(self) -> str:
        return str(self.get("anchor_state") or "")


@dataclass
class _Replay:
    active: dict[str, dict[str, Any]]
    generation_states: dict[tuple[str, str, str], str]
    release_ids: set[str]
    seen_generations: set[tuple[str, str]]
    seen_issue_seals: set[str]


def sha256_file(path: str | os.PathLike[str]) -> str:
    """对文件原始字节计算 SHA-256。"""
    h = hashlib.sha256()
    with pathlib.Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _normalize_digest(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise AnchorValidationError(f"{name} 必须是 64 位十六进制 SHA-256")
    return value.lower()


def _nonempty_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AnchorValidationError(f"{name} 必须是非空字符串")
    return value


def _normalize_at(value: Any) -> str:
    if value is None:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise AnchorValidationError("at 必须带时区")
        return value.isoformat(timespec="seconds")
    if not isinstance(value, str) or not value.strip():
        raise AnchorValidationError("at 必须是带时区的 ISO-8601 字符串")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise AnchorValidationError(f"at 不是合法 ISO-8601：{value!r}") from exc
    if parsed.tzinfo is None:
        raise AnchorValidationError("at 必须带时区")
    return text


def _is_iso_at(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _resolve_seal_digest(
    seal_sha256: str | os.PathLike[str] | None,
    seal_path: str | os.PathLike[str] | None,
) -> str:
    """接受 hash 或 seal 文件路径；两者都给时必须一致。"""
    actual = None
    path_value: Any = seal_path
    if path_value is None and isinstance(seal_sha256, os.PathLike):
        path_value, seal_sha256 = seal_sha256, None
    elif (path_value is None and isinstance(seal_sha256, str)
          and not _SHA256_RE.fullmatch(seal_sha256)):
        candidate = pathlib.Path(seal_sha256)
        if candidate.is_file():
            path_value, seal_sha256 = candidate, None
    if path_value is not None:
        p = pathlib.Path(path_value)
        if not p.is_file():
            raise AnchorValidationError(f"seal 文件不存在：{p}")
        actual = sha256_file(p)
    if actual is None:
        if seal_sha256 is None:
            raise AnchorValidationError("必须提供 seal_sha256 或 seal_path")
        return _normalize_digest(seal_sha256, "seal_sha256")
    if seal_sha256 is not None:
        supplied = _normalize_digest(seal_sha256, "seal_sha256")
        if supplied != actual:
            raise AnchorValidationError("提供的 seal_sha256 与 seal 文件实际 SHA-256 不一致")
    return actual


def _ledger_path(ledger: Any = None) -> pathlib.Path:
    if ledger is None:
        return pathlib.Path(DEFAULT_LEDGER)
    if isinstance(ledger, LocalAnchorLedger):
        return ledger.path
    return pathlib.Path(ledger)


def _canonical_line(record: Mapping[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _read_raw_records(path: pathlib.Path, *, missing_ok: bool) -> list[dict[str, Any]]:
    if not path.is_file():
        if missing_ok:
            return []
        raise AnchorLedgerError(f"锚账本不存在：{path}")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise AnchorLedgerError(f"锚账本不可读：{type(exc).__name__}: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AnchorLedgerError("锚账本不是合法 UTF-8") from exc
    out: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AnchorLedgerError(f"锚账本第 {lineno} 行不是合法 JSON") from exc
        if not isinstance(obj, dict):
            raise AnchorLedgerError(f"锚账本第 {lineno} 行不是 JSON 对象")
        out.append(obj)
    return out


def _check_shape(rec: Any, expected_seq: int) -> None:
    if not isinstance(rec, dict):
        raise AnchorLedgerError("锚记录必须是 JSON 对象")
    required = (
        "schema", "anchor_seq", "release_id", "report_key", "generation_id",
        "seal_sha256", "state", "replaces_seal_sha256", "at", "reason",
        "anchor_level",
    )
    missing = [k for k in required if k not in rec]
    if missing:
        raise AnchorLedgerError(f"锚记录缺字段：{missing}")
    if rec.get("schema") != SCHEMA:
        raise AnchorLedgerError(f"锚记录 schema 不支持：{rec.get('schema')!r}")
    if rec.get("anchor_level") != LOCAL_LEDGER_LEVEL:
        raise AnchorLedgerError("只接受 local_ledger 级记录；local_ledger 不是外部可信锚")
    seq = rec.get("anchor_seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq != expected_seq:
        raise AnchorLedgerError(f"anchor_seq 非严格单调：期望 {expected_seq}，得到 {seq!r}")
    for field in ("release_id", "report_key", "generation_id"):
        if not isinstance(rec.get(field), str) or not rec[field].strip():
            raise AnchorLedgerError(f"{field} 必须是非空字符串")
    if not isinstance(rec.get("seal_sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", rec["seal_sha256"]):
        raise AnchorLedgerError("seal_sha256 必须是 64 位小写十六进制")
    state = rec.get("state")
    if state not in STATES:
        raise AnchorLedgerError(f"未知锚状态：{state!r}")
    replaces = rec.get("replaces_seal_sha256")
    if replaces is not None and (
        not isinstance(replaces, str) or not re.fullmatch(r"[0-9a-f]{64}", replaces)
    ):
        raise AnchorLedgerError("replaces_seal_sha256 必须为空或 64 位小写十六进制")
    if not _is_iso_at(rec.get("at")):
        raise AnchorLedgerError("at 必须是带时区的 ISO-8601 时间")
    if not isinstance(rec.get("reason"), str):
        raise AnchorLedgerError("reason 必须是字符串")


def _validate_records(records: list[dict[str, Any]]) -> _Replay:
    """校验严格单调/不可重复，并回放得到当前有效代。"""
    active: dict[str, dict[str, Any]] = {}
    generation_states: dict[tuple[str, str, str], str] = {}
    release_ids: set[str] = set()
    seen_generations: set[tuple[str, str]] = set()
    seen_issue_seals: set[str] = set()
    pending: tuple[dict[str, Any], dict[str, Any]] | None = None

    for index, rec in enumerate(records, 1):
        _check_shape(rec, index)
        state = rec["state"]
        key, gen, seal = rec["report_key"], rec["generation_id"], rec["seal_sha256"]
        ident = (key, gen)

        if pending is not None:
            old, new = pending
            if state != STATE_SUPERSEDED:
                raise AnchorLedgerError("替代必须由 issued(新代) 紧跟 superseded(旧代) 成对写入")
            if (key, gen, seal) != (old["report_key"], old["generation_id"], old["seal_sha256"]):
                raise AnchorLedgerError("superseded 回执未指向被替代的旧代")
            if rec["release_id"] != new["release_id"]:
                raise AnchorLedgerError("替代对 release_id 不一致")
            if rec["replaces_seal_sha256"] is not None:
                raise AnchorLedgerError("旧代的 superseded 回执不得填写 replaces_seal_sha256")
            if rec.get("superseded_by_seal_sha256") != new["seal_sha256"]:
                raise AnchorLedgerError("superseded 回执缺少/错写 superseded_by_seal_sha256")
            if rec.get("superseded_by_generation_id") != new["generation_id"]:
                raise AnchorLedgerError("superseded 回执缺少/错写 superseded_by_generation_id")
            generation_states[(key, gen, seal)] = STATE_SUPERSEDED
            pending = None
            continue

        if state == STATE_SUPERSEDED:
            raise AnchorLedgerError("孤立的 superseded 回执：前面没有对应的 issued 替代记录")

        rid = rec["release_id"]
        if state == STATE_ISSUED:
            if ident in seen_generations:
                raise AnchorDuplicateError(f"重复 generation_id：{key}/{gen}")
            if seal in seen_issue_seals:
                raise AnchorDuplicateError("重复 seal_sha256：同一 seal 不能被两次签发")
            if rid in release_ids:
                raise AnchorDuplicateError(f"重复 release_id：{rid}")
            replaces = rec["replaces_seal_sha256"]
            old = active.get(key)
            if replaces is None:
                if rec.get("replaces_generation_id") is not None:
                    raise AnchorLedgerError("未填写 replaces_seal_sha256 却声明了 replaces_generation_id")
                if old is not None:
                    raise AnchorConflictError(f"{key} 已有当前有效代；替代必须走 record_supersede")
                active[key] = rec
            else:
                if old is None:
                    raise AnchorConflictError(f"{key} 无当前有效代，不能声明替代旧 seal")
                if replaces != old["seal_sha256"]:
                    raise AnchorConflictError("replaces_seal_sha256 与当前有效代 seal 不一致")
                rg = rec.get("replaces_generation_id")
                if rg is not None and rg != old["generation_id"]:
                    raise AnchorConflictError("replaces_generation_id 与当前有效代不一致")
                active[key] = rec
                pending = (old, rec)
            seen_generations.add(ident)
            seen_issue_seals.add(seal)
            release_ids.add(rid)
            generation_states[(key, gen, seal)] = STATE_ISSUED
            continue

        if state == STATE_REVOKED:
            if rid in release_ids:
                raise AnchorDuplicateError(f"重复 release_id：{rid}")
            cur = active.get(key)
            if cur is None:
                raise AnchorConflictError(f"{key} 当前无有效代，不能撤销")
            if (gen, seal) != (cur["generation_id"], cur["seal_sha256"]):
                raise AnchorConflictError("撤销目标不是账本当前有效代")
            if rec["replaces_seal_sha256"] is not None:
                raise AnchorLedgerError("revoked 记录不得填写 replaces_seal_sha256")
            active.pop(key)
            release_ids.add(rid)
            generation_states[(cur["report_key"], cur["generation_id"], cur["seal_sha256"])] = STATE_REVOKED
            continue

    if pending is not None:
        raise AnchorLedgerError("账本结束在 issued(新代) 与 superseded(旧代) 之间：替代未闭合")
    return _Replay(active, generation_states, release_ids, seen_generations, seen_issue_seals)


def read_records(ledger: Any = None) -> list[dict[str, Any]]:
    """读取并严格校验整个账本；损坏/非单调/重复时抛 ``AnchorError`` 子类。"""
    path = _ledger_path(ledger)
    records = _read_raw_records(path, missing_ok=False)
    _validate_records(records)
    return copy.deepcopy(records)


def validate_ledger(ledger: Any = None) -> dict[str, Any]:
    """只读校验账本，返回行数、末序号与当前指针摘要。"""
    path = _ledger_path(ledger)
    records = read_records(path)
    replay = _validate_records(records)
    return {
        "ok": True,
        "anchor_level": LOCAL_LEDGER_LEVEL,
        "anchored": False,
        "anchor_state": ANCHOR_STATE_UNANCHORED,
        "record_count": len(records),
        "last_seq": records[-1]["anchor_seq"] if records else 0,
        "current": {k: copy.deepcopy(v) for k, v in sorted(replay.active.items())},
        "limitation": LOCAL_LEDGER_LIMITATION,
    }


def _thread_lock(path: pathlib.Path) -> threading.RLock:
    key = str(path.resolve())
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def _locked(path: pathlib.Path, *, timeout: float = 15.0) -> Iterator[None]:
    """线程 + 跨进程的短临界区锁；锁文件与账本相邻。"""
    rlock = _thread_lock(path)
    with rlock:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(path.name + ".lock")
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        locked = False
        try:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    if os.name == "nt":
                        import msvcrt
                        if os.fstat(fd).st_size == 0:
                            os.write(fd, b"\0")
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise AnchorLedgerError("锚账本被其他写入者占用，获取锁超时") from exc
                    time.sleep(0.02)
            yield
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)


def _append_records(path: pathlib.Path, records: list[dict[str, Any]]) -> None:
    payload = "".join(_canonical_line(r) + "\n" for r in records).encode("utf-8")
    # 整批一次写入：替代必须由 issued(新) + superseded(旧) 同时进入账本。
    with path.open("ab") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())


def _write_receipt(record: Mapping[str, Any], record_path: str | os.PathLike[str]) -> None:
    path = pathlib.Path(record_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(
        json.dumps(record, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    os.replace(tmp, path)


def _release_id(requested: str | None, seq: int) -> str:
    if requested is not None:
        return _nonempty_str(requested, "release_id")
    return f"release-{seq:08d}-{uuid.uuid4().hex[:12]}"


def _record_base(
    *,
    seq: int,
    release_id: str,
    report_key: str,
    generation_id: str,
    seal_sha256: str,
    state: str,
    replaces_seal_sha256: str | None,
    at: str,
    reason: str,
) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "anchor_seq": seq,
        "release_id": release_id,
        "report_key": report_key,
        "generation_id": generation_id,
        "seal_sha256": seal_sha256,
        "state": state,
        "replaces_seal_sha256": replaces_seal_sha256,
        "at": at,
        "reason": reason,
        "anchor_level": LOCAL_LEDGER_LEVEL,
    }


def _load_for_write(path: pathlib.Path) -> tuple[list[dict[str, Any]], _Replay]:
    records = _read_raw_records(path, missing_ok=True)
    replay = _validate_records(records)
    return records, replay


def _assert_new_generation(replay: _Replay, report_key: str, generation_id: str, seal: str) -> None:
    if (report_key, generation_id) in replay.seen_generations:
        raise AnchorDuplicateError(f"重复 generation_id：{report_key}/{generation_id}")
    if seal in replay.seen_issue_seals:
        raise AnchorDuplicateError("重复 seal_sha256：同一 seal 不能被再次签发")


def _append_issue(
    path: pathlib.Path,
    report_key: str,
    generation_id: str,
    seal_sha256: str | os.PathLike[str] | None,
    *,
    seal_path: str | os.PathLike[str] | None,
    replaces_seal_sha256: str | None,
    replaces_generation_id: str | None,
    release_id: str | None,
    at: Any,
    reason: str,
    record_path: str | os.PathLike[str] | None,
    explicit_supersede: bool,
) -> dict[str, Any]:
    key = _nonempty_str(report_key, "report_key")
    gen = _nonempty_str(generation_id, "generation_id")
    digest = _resolve_seal_digest(seal_sha256, seal_path)
    at_text = _normalize_at(at)
    if not isinstance(reason, str):
        raise AnchorValidationError("reason 必须是字符串")
    old_digest = None if replaces_seal_sha256 is None else _normalize_digest(replaces_seal_sha256, "replaces_seal_sha256")
    old_gen = None if replaces_generation_id is None else _nonempty_str(replaces_generation_id, "replaces_generation_id")
    with _locked(path):
        records, replay = _load_for_write(path)
        _assert_new_generation(replay, key, gen, digest)
        cur = replay.active.get(key)
        if cur is None:
            if explicit_supersede:
                raise AnchorConflictError(f"{key} 没有可替代的当前有效代；首次签发请用 record_issue")
            if old_digest is not None or old_gen is not None:
                raise AnchorConflictError(f"{key} 无当前有效代，不能声明 replaces")
            seq = len(records) + 1
            rid = _release_id(release_id, seq)
            if rid in replay.release_ids:
                raise AnchorDuplicateError(f"重复 release_id：{rid}")
            rec = _record_base(
                seq=seq, release_id=rid, report_key=key, generation_id=gen,
                seal_sha256=digest, state=STATE_ISSUED, replaces_seal_sha256=None,
                at=at_text, reason=reason,
            )
            _append_records(path, [rec])
        else:
            # 已有当前代：无论从 record_issue 还是 record_supersede 进入，都追加
            # issued(新)+superseded(旧) 两行；旧行一字不改。
            if old_digest is not None and old_digest != cur["seal_sha256"]:
                raise AnchorConflictError("replaces_seal_sha256 与当前有效代不一致")
            if old_gen is not None and old_gen != cur["generation_id"]:
                raise AnchorConflictError("replaces_generation_id 与当前有效代不一致")
            seq = len(records) + 1
            rid = _release_id(release_id, seq)
            if rid in replay.release_ids:
                raise AnchorDuplicateError(f"重复 release_id：{rid}")
            new_rec = _record_base(
                seq=seq, release_id=rid, report_key=key, generation_id=gen,
                seal_sha256=digest, state=STATE_ISSUED,
                replaces_seal_sha256=cur["seal_sha256"], at=at_text, reason=reason,
            )
            new_rec["replaces_generation_id"] = cur["generation_id"]
            old_rec = _record_base(
                seq=seq + 1, release_id=rid, report_key=key,
                generation_id=cur["generation_id"], seal_sha256=cur["seal_sha256"],
                state=STATE_SUPERSEDED, replaces_seal_sha256=None, at=at_text,
                reason=f"superseded by {gen}",
            )
            old_rec["superseded_by_seal_sha256"] = digest
            old_rec["superseded_by_generation_id"] = gen
            tentative = records + [new_rec, old_rec]
            replay2 = _validate_records(tentative)
            if replay2.active.get(key) != new_rec:
                raise AnchorLedgerError("内部错误：替代后当前代未能切换")
            _append_records(path, [new_rec, old_rec])
            rec = new_rec
        # 写后重新读取验证，防止半截文件被当成成功。
        _validate_records(_read_raw_records(path, missing_ok=False))
    if record_path is not None:
        _write_receipt(rec, record_path)
    return copy.deepcopy(rec)


def record_issue(
    ledger: Any,
    report_key: str,
    generation_id: str,
    seal_sha256: str | os.PathLike[str] | None = None,
    *,
    seal_path: str | os.PathLike[str] | None = None,
    replaces_seal_sha256: str | None = None,
    replaces_generation_id: str | None = None,
    release_id: str | None = None,
    at: Any = None,
    reason: str = "",
    record_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """登记一份 seal 的签发。

    - 无当前有效代：追加一条 ``issued``。
    - 已有当前有效代且给了新的 generation/seal：按替代处理，追加
      ``issued(新)`` + ``superseded(旧)``；如显式调用 ``record_supersede`` 更清晰。
    - 重复 generation/seal/release 一律拒绝，不追加任何字节。
    """
    return _append_issue(
        _ledger_path(ledger), report_key, generation_id, seal_sha256,
        seal_path=seal_path, replaces_seal_sha256=replaces_seal_sha256,
        replaces_generation_id=replaces_generation_id, release_id=release_id,
        at=at, reason=reason, record_path=record_path, explicit_supersede=False,
    )


def record_supersede(
    ledger: Any,
    report_key: str,
    generation_id: str,
    seal_sha256: str | os.PathLike[str] | None = None,
    *,
    seal_path: str | os.PathLike[str] | None = None,
    replaces_seal_sha256: str | None = None,
    replaces_generation_id: str | None = None,
    release_id: str | None = None,
    at: Any = None,
    reason: str = "",
    record_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """以新代替代当前有效代；``generation_id``/``seal_sha256`` 指向新代。

    追加两条记录并返回新的 ``issued`` 记录；旧代追加 ``superseded`` 回执。
    旧账本行和旧 seal 文件均不改动。第一次签发没有旧代时请用 ``record_issue``。
    """
    return _append_issue(
        _ledger_path(ledger), report_key, generation_id, seal_sha256,
        seal_path=seal_path, replaces_seal_sha256=replaces_seal_sha256,
        replaces_generation_id=replaces_generation_id, release_id=release_id,
        at=at, reason=reason, record_path=record_path, explicit_supersede=True,
    )


def record_revoke(
    ledger: Any,
    report_key: str,
    generation_id: str | os.PathLike[str] | None = None,
    *,
    seal_sha256: str | os.PathLike[str] | None = None,
    seal_path: str | os.PathLike[str] | None = None,
    release_id: str | None = None,
    at: Any = None,
    reason: str = "revoked",
    record_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """撤销当前有效代：只向锚账本追加 ``revoked``，不改旧 seal。

    ``generation_id`` 可省略（默认撤销当前代），也可明确指定当前代作为防误写检查。
    若第三个位置参数是 64 位 hash 或存在的 seal 文件路径，会按 seal 目标解析。
    """
    path = _ledger_path(ledger)
    key = _nonempty_str(report_key, "report_key")
    target_gen: str | None = None
    if generation_id is not None:
        if isinstance(generation_id, os.PathLike):
            if seal_path is not None:
                raise AnchorValidationError("seal_path 重复提供")
            seal_path, generation_id = generation_id, None
        elif isinstance(generation_id, str) and _SHA256_RE.fullmatch(generation_id):
            if seal_sha256 is not None:
                raise AnchorValidationError("seal_sha256 重复提供")
            seal_sha256, generation_id = generation_id, None
        elif isinstance(generation_id, str) and not generation_id.strip():
            raise AnchorValidationError("generation_id 不能为空字符串")
        else:
            target_gen = str(generation_id)
    target_digest = None
    if seal_sha256 is not None or seal_path is not None:
        target_digest = _resolve_seal_digest(seal_sha256, seal_path)
    at_text = _normalize_at(at)
    if not isinstance(reason, str) or not reason:
        raise AnchorValidationError("撤销必须给出非空 reason")
    with _locked(path):
        records, replay = _load_for_write(path)
        if key not in replay.active:
            if any(r["report_key"] == key for r in records):
                raise AnchorConflictError(f"{key} 当前无有效代（可能已撤销），不能重复撤销")
            raise AnchorNotFound(f"锚账本中没有 report_key：{key}")
        cur = replay.active[key]
        if target_gen is not None and target_gen != cur["generation_id"]:
            raise AnchorConflictError("撤销目标 generation_id 不是当前有效代")
        if target_digest is not None and target_digest != cur["seal_sha256"]:
            raise AnchorConflictError("撤销目标 seal 不是当前有效代")
        seq = len(records) + 1
        rid = _release_id(release_id, seq)
        if rid in replay.release_ids:
            raise AnchorDuplicateError(f"重复 release_id：{rid}")
        rec = _record_base(
            seq=seq, release_id=rid, report_key=key, generation_id=cur["generation_id"],
            seal_sha256=cur["seal_sha256"], state=STATE_REVOKED,
            replaces_seal_sha256=None, at=at_text, reason=reason,
        )
        _append_records(path, [rec])
        _validate_records(_read_raw_records(path, missing_ok=False))
    if record_path is not None:
        _write_receipt(rec, record_path)
    return copy.deepcopy(rec)


def current(report_key: str, ledger: Any = None) -> dict[str, Any] | None:
    """回放锚账本，返回 ``report_key`` 当前有效的 issued 记录；撤销后为 ``None``。

    ``ledger=None`` 时使用仓库默认本机账本；也可传 ``ledger=路径``。账本损坏会抛
    ``AnchorError`` 子类，不会退回按本地 seal 猜测当前。
    """
    path = _ledger_path(ledger)
    records = _read_raw_records(path, missing_ok=True)
    replay = _validate_records(records)
    rec = replay.active.get(report_key)
    return copy.deepcopy(rec) if rec is not None else None


def _fail(
    base: dict[str, Any],
    *,
    status: str,
    anchor_state: str,
    message: str,
    **extra: Any,
) -> dict[str, Any]:
    """构造统一的失败结果（``AnchorVerification``，其真值为 False）。"""
    base.update(extra)
    base["ok"] = False
    base["status"] = status
    base["anchor_state"] = anchor_state
    base["errors"] = [message]
    return base


def verify_record(
    record_path: str | os.PathLike[str] | Mapping[str, Any],
    seal_path: str | os.PathLike[str],
    ledger: Any = None,
) -> dict[str, Any]:
    """校验一份本机锚 receipt 对应的 seal，并只按锚账本判定当前/回滚/撤销。

    ``record_path`` 是 ``record_issue``/``record_supersede`` 写出的 issued 记录
    回执（也可是 revoked 回执或等值 JSON；为便于调用也接受映射对象）。

    返回 dict，核心字段：

    - ``ok``：本地账本一致且该记录是当前有效代；**不表示已有外部可信锚**。
    - ``anchor_state``：本机实现在通过时仍只能为 ``unanchored``；失败为
      ``mismatch`` / ``rollback_suspected`` / ``revoked`` / ``superseded`` /
      ``unavailable``。
    - ``anchored`` 恒为 ``False``，``anchor_level`` 恒为 ``local_ledger``；
      ``rollback_suspected/revoked/superseded/hash_matches`` 给出机器原因。

    判定顺序：读 receipt 与实际 seal 字节 → 校验摘要和记录字段 → 校验账本严格
    单调 → receipt 必须原样存在于账本 → 只按账本当前有效代判定。旧 receipt +
    旧 seal 即使自洽，只要已被替代/撤销，也不会通过。
    """
    base: AnchorVerification = AnchorVerification({
        "ok": False,
        "status": "unavailable",
        "anchor_state": "unavailable",
        "anchor_level": LOCAL_LEDGER_LEVEL,
        "anchored": False,
        "external_trusted": False,
        "local_only": True,
        "locally_consistent": False,
        "hash_matches": False,
        "rollback_suspected": False,
        "revoked": False,
        "superseded": False,
        "record": None,
        "current": None,
        "errors": [],
        "limitation": LOCAL_LEDGER_LIMITATION,
    })

    try:
        if isinstance(record_path, Mapping):
            candidate: Any = dict(record_path)
        else:
            rp = pathlib.Path(record_path)
            if not rp.is_file():
                return _fail(base, status="receipt_missing", anchor_state="unavailable",
                             message=f"锚记录文件不存在：{rp}")
            candidate = json.loads(rp.read_text(encoding="utf-8"))
        if not isinstance(candidate, dict):
            return _fail(base, status="receipt_invalid", anchor_state="invalid",
                         message="锚记录必须是 JSON 对象")
        base["record"] = copy.deepcopy(candidate)
    except Exception as exc:  # noqa: BLE001
        return _fail(base, status="receipt_invalid", anchor_state="invalid",
                     message=f"锚记录不可读/不可解析：{type(exc).__name__}: {exc}")

    candidate_key = candidate.get("report_key")
    path = _ledger_path(ledger)
    records: list[dict[str, Any]] | None = None
    replay: _Replay | None = None
    ledger_error: str | None = None
    if not path.is_file():
        ledger_error = f"锚账本不存在：{path}（无外部锚，不能以本地 seal 自证）"
    else:
        try:
            records = _read_raw_records(path, missing_ok=False)
            replay = _validate_records(records)
            active_now = replay.active.get(candidate_key) if isinstance(candidate_key, str) else None
            base["current"] = copy.deepcopy(active_now) if active_now is not None else None
        except AnchorError as exc:
            ledger_error = f"锚账本校验失败：{exc}"

    try:
        actual = sha256_file(seal_path)
    except OSError as exc:
        return _fail(base, status="seal_unavailable", anchor_state="unavailable",
                     message=f"seal 文件不可读：{type(exc).__name__}: {exc}")
    expected = candidate.get("seal_sha256")
    hash_matches = isinstance(expected, str) and _SHA256_RE.fullmatch(expected) is not None \
        and expected.lower() == actual
    base["hash_matches"] = bool(hash_matches)
    if not hash_matches:
        return _fail(base, status="hash_mismatch", anchor_state="mismatch",
                     message="seal 文件实际 SHA-256 与锚记录 seal_sha256 不一致")
    if ledger_error is not None:
        status = "ledger_unavailable" if records is None and replay is None and not path.is_file() else "ledger_invalid"
        return _fail(base, status=status, anchor_state="unavailable", message=ledger_error)
    assert records is not None and replay is not None
    active = replay.active.get(candidate_key) if isinstance(candidate_key, str) else None
    base["current"] = copy.deepcopy(active) if active is not None else None
    exact = next((r for r in records if r == candidate), None)
    if exact is None:
        return _fail(base, status="not_in_ledger", anchor_state="mismatch",
                     message="该 receipt 不在锚账本中（可能伪造、旧格式或账本被替换）")

    status_key = (
        str(candidate_key), str(candidate.get("generation_id")),
        str(candidate.get("seal_sha256")),
    )
    generation_state = replay.generation_states.get(status_key)
    if candidate.get("state") == STATE_REVOKED or generation_state == STATE_REVOKED:
        base["revoked"] = True
        return _fail(base, status="revoked", anchor_state="revoked",
                     message="锚账本已撤销该代；旧 seal 未被改写也不能作为当前交付")
    if candidate.get("state") == STATE_SUPERSEDED:
        base["superseded"] = True
        return _fail(base, status="superseded", anchor_state="superseded",
                     message="这是旧代的 superseded 回执，不是当前有效代")
    if generation_state == STATE_SUPERSEDED:
        base["superseded"] = True
        base["rollback_suspected"] = True
        return _fail(base, status="rollback_suspected", anchor_state="rollback_suspected",
                     message="旧 generation 的 receipt/seal 自洽但已被新代替代：疑似回滚旧记录")
    if active is None or active != candidate:
        base["rollback_suspected"] = True
        return _fail(base, status="not_current", anchor_state="rollback_suspected",
                     message="该 receipt 不是锚账本当前有效代")

    base["ok"] = True
    base["status"] = "ok"
    base["anchor_state"] = ANCHOR_STATE_UNANCHORED
    base["locally_consistent"] = True
    return base


class LocalAnchorLedger:
    """绑定路径的本地锚适配器。

    ``anchor_level`` 为 ``local_ledger``，永远不是外部可信锚；``verify_record``
    通过时也只返回 ``anchor_state="unanchored"``。
    """

    anchor_level = LOCAL_LEDGER_LEVEL
    anchored = False
    external_trusted = False
    limitation = LOCAL_LEDGER_LIMITATION

    def __init__(self, ledger: str | os.PathLike[str] = DEFAULT_LEDGER):
        self.path = pathlib.Path(ledger)

    def read_records(self) -> list[dict[str, Any]]:
        return read_records(self.path)

    def validate(self) -> dict[str, Any]:
        return validate_ledger(self.path)

    def current(self, report_key: str) -> dict[str, Any] | None:
        return current(report_key, self.path)

    def record_issue(self, report_key: str, generation_id: str,
                     seal_sha256: str | os.PathLike[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        return record_issue(self.path, report_key, generation_id, seal_sha256, **kwargs)

    def record_supersede(self, report_key: str, generation_id: str,
                         seal_sha256: str | os.PathLike[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        return record_supersede(self.path, report_key, generation_id, seal_sha256, **kwargs)

    def record_revoke(self, report_key: str, generation_id: str | os.PathLike[str] | None = None,
                      **kwargs: Any) -> dict[str, Any]:
        return record_revoke(self.path, report_key, generation_id, **kwargs)

    def verify_record(self, record_path: str | os.PathLike[str] | Mapping[str, Any],
                      seal_path: str | os.PathLike[str]) -> dict[str, Any]:
        return verify_record(record_path, seal_path, self.path)


# 对外名称：本地适配器实现了 v3.0 的最小 AnchorAdapter 方法集。
LocalAnchorAdapter = LocalAnchorLedger
AnchorAdapter = LocalAnchorLedger
LocalLedger = LocalAnchorLedger


__all__ = [
    "ANCHOR_LEVEL", "ANCHOR_STATE_UNANCHORED", "AnchorAdapter", "AnchorConflictError",
    "AnchorDuplicateError", "AnchorError", "AnchorLedgerError", "AnchorNotFound",
    "AnchorValidationError", "DEFAULT_LEDGER", "LOCAL_LEDGER_LIMITATION",
    "LOCAL_LEDGER_LEVEL", "LocalAnchorAdapter", "LocalAnchorLedger", "LocalLedger",
    "AnchorVerification",
    "SCHEMA", "SCHEMA_VERSION", "STATES", "STATE_ISSUED", "STATE_REVOKED",
    "STATE_SUPERSEDED", "current", "read_records", "record_issue", "record_revoke",
    "record_supersede", "sha256_file", "validate_ledger", "verify_record",
]
