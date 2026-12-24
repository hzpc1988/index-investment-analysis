# -*- coding: utf-8 -*-
"""ETF 生命周期硬筛：官方公告确认的终止上市/清算/合同终止事实。

本模块只读取仓内可复核的官方证据台账
``official_evidence/etf_lifecycle.json``，不猜测、不拿“没查到公告”当存续证明。
状态事实生效后不受 T/T-1/T-2 日频窗口限制；目标日早于生效日时不得用未来公告
回溯否决。命中硬筛的候选直接判不合格并停止补价格/净值/份额。

状态优先级（与最终统一口径一致）：
* 已终止上市/清算/合同终止、或最后交易日已过 → 明确不合格；
* 停牌/暂停申赎、且尚未进入清算 → 可交易性不合格；
* 无官方不利记录 → 不据此判合格，也不阻断后续常规资格核验。
"""
from __future__ import annotations

import datetime as dt
import json
import pathlib
from functools import lru_cache
from typing import Any

BASE = pathlib.Path(__file__).resolve().parent
LEDGER_PATH = BASE / "official_evidence" / "etf_lifecycle.json"

LIFECYCLE_SCHEMA = "iia-etf-lifecycle-ledger/1"
_TERMINAL_STATES = frozenset({"terminated_liquidated", "terminated", "liquidated", "liquidation", "contract_terminated"})


def _date(value: Any) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


@lru_cache(maxsize=1)
def _load_cached(path_str: str, mtime_ns: int, size: int) -> dict[str, Any]:
    try:
        obj = json.loads(pathlib.Path(path_str).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(obj, dict) or obj.get("schema") != LIFECYCLE_SCHEMA:
        return {}
    recs = obj.get("records")
    return recs if isinstance(recs, dict) else {}


def ledger() -> dict[str, Any]:
    """返回完整台账（含 schema/checked_at）；不可读时返回空结构。"""
    try:
        st = LEDGER_PATH.stat()
        obj = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        if isinstance(obj, dict) and obj.get("schema") == LIFECYCLE_SCHEMA:
            return obj
    except (OSError, ValueError):
        pass
    return {"schema": LIFECYCLE_SCHEMA, "records": {}, "unreadable": True}


def records() -> dict[str, Any]:
    try:
        st = LEDGER_PATH.stat()
        return _load_cached(str(LEDGER_PATH), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}


def lookup(code: str, target_date: Any) -> dict[str, Any]:
    """返回候选在目标日 T 的生命周期判定（只表达官方台账已知事实）。

    返回字段：
      state: 台账状态；无官方不利记录时为 ``no_adverse_record``。
      hard_disqualified: True 时直接判不合格，不再补价/净值/份额。
      reject_reason_code / reject_reason_text: 对外的明确否决原因。
      evidence: 官方证据文件名 + sha256 + 事实摘要（可写入审计/报告）。
    """
    code_s = str(code or "").strip()
    target = _date(target_date)
    rec = records().get(code_s)
    if not isinstance(rec, dict):
        return {"code": code_s, "state": "no_adverse_record", "hard_disqualified": False,
                "status_text": "未发现终止/清算官方记录（不等于存续证明）",
                "evidence": [], "effective_from": None, "last_trade_date": None}
    state = str(rec.get("state") or "unknown")
    last_trade = _date(rec.get("last_trade_date"))
    effective = _date(rec.get("effective_from")) or _date(rec.get("termination_listing_date")) \
        or _date(rec.get("liquidation_start_date"))
    suspension = _date(rec.get("suspension_start"))
    evidence = [dict(e) for e in (rec.get("evidence") or []) if isinstance(e, dict)]
    base = {
        "code": code_s,
        "name": rec.get("name") or "",
        "full_name": rec.get("full_name") or rec.get("name") or "",
        "state": state,
        "status_text": str(rec.get("status_text") or state),
        "last_trade_date": rec.get("last_trade_date"),
        "last_operating_date": rec.get("last_operating_date"),
        "suspension_start": rec.get("suspension_start"),
        "termination_listing_date": rec.get("termination_listing_date"),
        "liquidation_start_date": rec.get("liquidation_start_date"),
        "effective_from": rec.get("effective_from"),
        "evidence": evidence,
    }
    if state in _TERMINAL_STATES:
        triggered = False
        if effective is not None and target is not None and target >= effective:
            triggered = True
        if last_trade is not None and target is not None and target > last_trade:
            triggered = True
        if triggered:
            base.update({
                "hard_disqualified": True,
                "reject_reason_code": str(rec.get("reject_reason_code") or "etf_terminated_liquidated"),
                "reject_reason_text": str(rec.get("reject_reason_text")
                                          or f"无合格ETF：候选ETF{rec.get('status_text') or '已终止上市/清算'}"),
            })
        else:
            base.update({"hard_disqualified": False,
                         "reject_reason_code": "", "reject_reason_text": ""})
        return base
    # 尚未清算但公告明确停牌/暂停申赎：可交易性不合格。
    if suspension is not None and target is not None and target >= suspension:
        base.update({
            "hard_disqualified": True,
            "reject_reason_code": "etf_not_tradable",
            "reject_reason_text": "无合格ETF：候选ETF停牌/暂停申赎",
        })
        return base
    base.update({"hard_disqualified": False, "reject_reason_code": "", "reject_reason_text": ""})
    return base


def verify_evidence() -> list[str]:
    """校验台账所引用的官方证据文件存在且 sha256 与归档时一致。"""
    problems: list[str] = []
    led = ledger()
    ev_dir = BASE / "official_evidence" / "etf_20261224"
    for code, rec in (led.get("records") or {}).items():
        if not isinstance(rec, dict):
            problems.append(f"{code}: 记录不是对象")
            continue
        for ev in rec.get("evidence") or []:
            if not isinstance(ev, dict) or not ev.get("file"):
                problems.append(f"{code}: 证据缺少文件名")
                continue
            p = ev_dir / str(ev["file"])
            if not p.is_file():
                problems.append(f"{code}: 缺少证据文件 {ev['file']}")
                continue
            import hashlib
            got = hashlib.sha256(p.read_bytes()).hexdigest()
            if ev.get("sha256") and got != ev.get("sha256"):
                problems.append(f"{code}: {ev['file']} sha256 不一致")
    manifest = ev_dir / "manifest.json"
    if not manifest.is_file():
        problems.append("缺少 official_evidence/etf_20261224/manifest.json")
    return problems
