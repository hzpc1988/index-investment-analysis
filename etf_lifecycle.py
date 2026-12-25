# -*- coding: utf-8 -*-
"""ETF 生命周期硬筛：官方公告确认的终止上市/清算/合同终止事实。

本模块只读取仓内可复核的官方证据台账
``official_evidence/etf_lifecycle.json``，不猜测、不拿“没查到公告”当存续证明。
状态事实生效后不受 T/T-1/T-2 日频窗口限制；目标日早于生效日时不得用未来公告
回溯否决。命中硬筛的候选直接判不合格并停止补价格/净值/份额。

状态优先级（与最终统一口径一致）：
* 台账有截至 T 已发布且已生效的终止上市/清算/合同终止记录、或最后交易日已过
  → 明确不合格；
* 公告已发布但截至 T 尚未生效 → 只写当时尚未生效，不提前否决；
* 停牌/暂停申赎、且截至 T 已生效且尚未进入清算 → 可交易性不合格；
* 台账明确覆盖完整且截至 T 无不利记录 → ``no_adverse_record``，固定写
  “未发现终止/清算公告记录（不等于已确认正常存续）”，不改判；
* 台账不可用、未声明全量覆盖或查无状态 → ``unverified``，写“状态未核实”，
  不冒充已核验存续，也不据此改判。当前静态台账只收已核实的少数硬事实，
  不代表全市场存续状态已核验。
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
    return obj


def ledger() -> dict[str, Any]:
    """返回完整台账（含 schema/coverage/checked_at）；不可读时返回空结构。"""
    try:
        st = LEDGER_PATH.stat()
        obj = _load_cached(str(LEDGER_PATH), st.st_mtime_ns, st.st_size)
        if isinstance(obj, dict) and obj.get("schema") == LIFECYCLE_SCHEMA:
            return obj
    except (OSError, ValueError):
        pass
    return {"schema": LIFECYCLE_SCHEMA, "records": {}, "unreadable": True,
            "coverage": {"complete": False}}


def records() -> dict[str, Any]:
    recs = ledger().get("records")
    return recs if isinstance(recs, dict) else {}


def _coverage_complete_for(led: dict[str, Any], target: dt.date | None) -> bool:
    """台账是否明确声明覆盖完整且覆盖目标日 T。缺 coverage/仅当前几条记录不算。"""
    cov = led.get("coverage")
    if target is None or not isinstance(cov, dict) or cov.get("complete") is not True:
        return False
    start = _date(cov.get("from"))
    through = _date(cov.get("through") or cov.get("as_of"))
    if start is not None and target < start:
        return False
    if through is not None and target > through:
        return False
    return True


def lookup(code: str, target_date: Any) -> dict[str, Any]:
    """返回候选在目标日 T 的生命周期判定（只表达截至 T 可见的台账事实）。

    返回字段：
      state: 已生效硬事实为台账状态；覆盖完整且无记录为 ``no_adverse_record``；
             台账不可用、未声明全量覆盖或查无状态为 ``unverified``；公告已发布
             但截至 T 尚未生效为 ``announced_pending``。
      hard_disqualified: True 时直接判不合格，不再补价/净值/份额。
      reject_reason_code / reject_reason_text: 对外的明确否决原因。
      evidence: 官方证据文件名 + sha256 + 事实摘要（可写入审计/报告）。
    """
    code_s = str(code or "").strip()
    target = _date(target_date)
    led = ledger()
    rec = (led.get("records") or {}).get(code_s) if isinstance(led.get("records"), dict) else None
    if not isinstance(rec, dict):
        if _coverage_complete_for(led, target):
            state, status_text = "no_adverse_record", "未发现终止/清算公告记录（不等于已确认正常存续）"
        else:
            state, status_text = "unverified", "状态未核实"
        return {"code": code_s, "state": state, "hard_disqualified": False,
                "status_text": status_text, "evidence": [],
                "effective_from": None, "last_trade_date": None}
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
        "announced_at": rec.get("announced_at"),
        "evidence": evidence,
    }
    if state in _TERMINAL_STATES:
        published = _date(rec.get("announced_at") or rec.get("published_at"))
        visible_from = published or effective or last_trade
        if target is None or (visible_from is not None and target < visible_from):
            hist = str(target) if target is not None else "历史日"
            base.update({
                "state": "unverified", "hard_disqualified": False,
                "status_text": f"目标日{hist}时尚未发布终止/清算公告（当时未发现终止记录，状态未核实）",
                "reject_reason_code": "", "reject_reason_text": "",
            })
            return base
        # 有明确生效日的，生效日前即使最后交易日已过也只写“已发布、尚未生效”，
        # 不能拿未来的清算事实或停牌后段倒灌历史 T；只有缺生效日时才用最后交易日。
        if target is None:
            triggered = False
        elif effective is not None:
            triggered = target >= effective
        else:
            triggered = bool(last_trade is not None and target > last_trade)
        if triggered:
            base.update({
                "hard_disqualified": True,
                "reject_reason_code": str(rec.get("reject_reason_code") or "etf_terminated_liquidated"),
                "reject_reason_text": str(rec.get("reject_reason_text")
                                          or f"无合格ETF：候选ETF{rec.get('status_text') or '已终止上市/清算'}"),
            })
        else:
            base.update({"state": "announced_pending", "hard_disqualified": False,
                         "status_text": f"目标日{target.isoformat()}时终止/清算公告已发布、尚未生效",
                         "reject_reason_code": "", "reject_reason_text": ""})
        return base
    # 尚未清算但公告明确停牌/暂停申赎：可交易性不合格。
    published = _date(rec.get("announced_at") or rec.get("published_at"))
    visible_from = published or suspension
    if suspension is not None and target is not None and target < visible_from:
        base.update({
            "state": "unverified", "hard_disqualified": False,
            "status_text": f"目标日{target.isoformat()}时尚未发布停牌/暂停申赎公告（当时未发现记录，状态未核实）",
            "reject_reason_code": "", "reject_reason_text": "",
        })
        return base
    if suspension is not None and target is not None and target >= suspension:
        base.update({
            "hard_disqualified": True,
            "reject_reason_code": "etf_not_tradable",
            "reject_reason_text": "无合格ETF：候选ETF停牌/暂停申赎",
        })
        return base
    if suspension is not None and target is not None:
        base.update({
            "state": "announced_pending", "hard_disqualified": False,
            "status_text": f"目标日{target.isoformat()}时停牌/暂停申赎公告已发布、尚未生效",
            "reject_reason_code": "", "reject_reason_text": "",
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
