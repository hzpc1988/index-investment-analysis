# -*- coding: utf-8 -*-
"""v446 发布/锚管理器：签发后的 seal 交给独立锚并回读当前状态。

v446 先保持 v445 的默认本机 append-only 账本作为“本机防误回滚账本”，它**不是**
合格外部可信锚：成功登记只返回 anchor_state=unanchored / delivery_state=
sealed_unanchored。v447 起可配置签名回执/受管 CI 外部锚，只有经过外部信任根
验证的记录才返回 anchored / sealed_anchored。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
from typing import Any

import report_contract as C


def ledger_path(root: pathlib.Path) -> pathlib.Path:
    env = os.environ.get("IIA_ANCHOR_LEDGER", "").strip()
    root = pathlib.Path(root).resolve()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    return (root.parent / ".iia_anchor" / "atlas_v3_ledger.jsonl").resolve()


def _delivery_state_path(out: pathlib.Path) -> pathlib.Path:
    return out / C.DELIVERY_STATE_NAME


def _write_json_atomic(path: pathlib.Path, obj: Any) -> None:
    if path.exists():
        C.set_readonly(path, False)
    tmp = path.with_name(path.name + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                   encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def anchor_generation(root: pathlib.Path, out: pathlib.Path, *, guard: Any = None) -> dict[str, Any]:
    """把刚签发的 seal 写入配置的锚。默认本机账本只算 unanchored。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    seal_path = out / C.SEAL_NAME
    seal = json.loads(seal_path.read_text(encoding="utf-8"))
    seal_sha = C.sha256_file(seal_path)
    report_key = str(seal.get("report_key") or "")
    generation_id = str(seal.get("generation_id") or "")
    receipt_path = out / C.ANCHOR_RECEIPT_NAME
    # v447：若配置了受管 CI 外部锚（环境或仓外 .iia_anchor/ci_anchor_config.json），
    # 只有 CI 签名回执验签并通过当前账本回放才返回 anchored。
    try:
        import external_anchor
        cfg = external_anchor.ci_config(root)
    except Exception:  # noqa: BLE001
        external_anchor = None
        cfg = None
    if cfg and external_anchor is not None:
        _ci_err = None
        if cfg.get("ci_enabled", True):
            try:
                res = external_anchor.anchor_via_github(root, out, seal, cfg)
                state = {
                    "schema": C.SCHEMA_DELIVERY_STATE,
                    "report_key": report_key, "generation_id": generation_id,
                    "seal_sha256": seal_sha, "anchor_seq": res.get("anchor_seq"),
                    "release_id": res.get("release_id"),
                    "anchor_level": "ci_signed", "anchor_state": "anchored",
                    "anchored": True, "external_trusted": True,
                    "delivery_state": "sealed_anchored", "ci": res.get("ci"),
                    "recorded_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                }
                _write_json_atomic(_delivery_state_path(out), state)
                return {"ok": True, **state}
            except Exception as exc:  # noqa: BLE001
                _ci_err = f"{type(exc).__name__}: {exc}"
        # 受管 CI 被账单/网络等阻断时，只允许仓外独立密钥的可信签名回执兜底；
        # 仍写同一已签名账本，anchor_level=signed_external_key（不得冒充 CI）。
        if cfg.get("fallback_signing_key") or os.environ.get("IIA_ANCHOR_SIGNING_KEY_PATH"):
            try:
                res = external_anchor.anchor_via_local_key(root, out, seal, cfg)
                state = {
                    "schema": C.SCHEMA_DELIVERY_STATE,
                    "report_key": report_key, "generation_id": generation_id,
                    "seal_sha256": seal_sha, "anchor_seq": res.get("anchor_seq"),
                    "release_id": res.get("release_id"),
                    "anchor_level": "signed_external_key", "anchor_state": "anchored",
                    "anchored": True, "external_trusted": True,
                    "delivery_state": "sealed_anchored", "anchor_type": "signed_receipt",
                    "limitation": res.get("limitation"),
                    "ci_error": _ci_err,
                    "recorded_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                }
                _write_json_atomic(_delivery_state_path(out), state)
                return {"ok": True, **state}
            except Exception as exc:  # noqa: BLE001
                _ci_err = (_ci_err + "；" if _ci_err else "") + f"signed_receipt: {type(exc).__name__}: {exc}"
        state = {
            "schema": C.SCHEMA_DELIVERY_STATE,
            "report_key": report_key, "generation_id": generation_id,
            "seal_sha256": seal_sha, "anchor_level": "ci_signed",
            "anchor_state": "unavailable", "anchored": False,
            "external_trusted": False, "delivery_state": "sealed_unanchored",
            "error": _ci_err or "外部锚不可用",
            "recorded_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _write_json_atomic(_delivery_state_path(out), state)
        return {"ok": False, **state}
    try:
        import report_anchor
        ledger = ledger_path(root)
        rec = report_anchor.record_issue(
            ledger, report_key, generation_id, seal_sha256=seal_sha,
            reason="atlas final report issued (auditor-sealed)", record_path=receipt_path)
        state = {
            "schema": C.SCHEMA_DELIVERY_STATE,
            "report_key": report_key,
            "generation_id": generation_id,
            "seal_sha256": seal_sha,
            "anchor_seq": rec.get("anchor_seq"),
            "release_id": rec.get("release_id"),
            "anchor_level": "local_ledger",
            "anchor_state": "unanchored",
            "anchored": False,
            "external_trusted": False,
            "delivery_state": "sealed_unanchored",
            "limitation": report_anchor.LOCAL_LEDGER_LIMITATION,
            "recorded_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _write_json_atomic(_delivery_state_path(out), state)
        C.set_readonly(receipt_path, True)
        return {"ok": True, **state}
    except Exception as exc:  # noqa: BLE001 - 锚失败只允许 sealed_unanchored，不伪造已锚定
        state = {
            "schema": C.SCHEMA_DELIVERY_STATE,
            "report_key": report_key, "generation_id": generation_id,
            "seal_sha256": seal_sha, "anchor_level": "local_ledger",
            "anchor_state": "unavailable", "anchored": False,
            "external_trusted": False, "delivery_state": "sealed_unanchored",
            "error": f"{type(exc).__name__}: {exc}",
            "recorded_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        _write_json_atomic(_delivery_state_path(out), state)
        return {"ok": False, **state}


def verify_current(root: pathlib.Path, out: pathlib.Path, seal: dict[str, Any],
                   *, allow_unregistered_initial: bool = False,
                   online: bool = True,
                   anchor_cache: dict | None = None) -> dict[str, Any]:
    """只按锚当前序号/回执判断；不拿本地 seal 自证当前。

    缺锚回执默认 fail-closed。唯一的例外是调用方显式声明“处于初始签发
    尚未登记锚”阶段（``allow_unregistered_initial=True``）且本地
    delivery_state 仍是 single_audit 写出的初始未锚状态；最终 verify/清理
    入口不得打开该开关，避免删除回执并把 delivery_state 改回 unanchored
    就把已封存包降级成可验收未锚包。
    """
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    seal_path = out / C.SEAL_NAME
    try:
        seal_sha = C.sha256_file(seal_path)
    except OSError:
        return {"ok": False, "anchor_state": "unavailable", "anchored": False,
                "delivery_state": "invalid", "errors": ["seal 不可读"]}
    receipt = out / C.ANCHOR_RECEIPT_NAME
    if not receipt.is_file():
        # 缺回执不能默认当作普通 unanchored：那允许攻击者删除外部锚回执并把
        # 本地未签 state 重写成初始态来洗掉锚定。仅显式初始签发阶段允许初始态。
        ds_path = _delivery_state_path(out)
        ds: dict[str, Any] = {}
        if ds_path.is_file():
            try:
                parsed = json.loads(ds_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    ds = parsed
            except Exception:  # noqa: BLE001
                ds = {}
        if not ds:
            return {"ok": False, "anchor_state": "unavailable", "anchored": False,
                    "delivery_state": "invalid",
                    "errors": ["缺少锚回执与 delivery_state（锚状态不可用）"]}
        bound = (ds.get("seal_sha256") == seal_sha
                 and str(ds.get("report_key") or "") == str(seal.get("report_key") or "")
                 and str(ds.get("generation_id") or "") == str(seal.get("generation_id") or ""))
        if not bound:
            return {"ok": False, "anchor_state": "unavailable", "anchored": False,
                    "delivery_state": "invalid",
                    "errors": ["delivery_state 与当前 seal 不匹配（锚状态不可用）"]}
        _ds_state = str(ds.get("anchor_state") or "unavailable")
        initial_unanchored = (
            allow_unregistered_initial
            and _ds_state == "unanchored"
            and ds.get("anchored") is False
            and str(ds.get("anchor_level") or "") == "none"
            and ds.get("delivery_state") == "sealed_unanchored"
        )
        if initial_unanchored:
            return {"ok": True, "anchor_state": "unanchored", "anchored": False,
                    "anchor_level": "none", "delivery_state": "sealed_unanchored",
                    "external_trusted": False, "initial_unregistered": True,
                    "limitation": "初始签发阶段：尚未登记锚。"}
        err = str(ds.get("error") or "缺少锚回执：最终验证拒绝未锚/已降级状态")
        return {"ok": False, "anchor_state": "unavailable",
                "anchored": False, "delivery_state": "sealed_unanchored",
                "errors": [err]}
    try:
        # v447：若回执为 CI 签名回执，走外部信任根验证。
        raw = json.loads(receipt.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("anchor_type") in ("github_ci_signed", "signed_receipt"):
            try:
                import external_anchor
                return external_anchor.verify_receipt(
                    root, out, seal, raw, online=online, ledger_cache=anchor_cache)
            except ImportError:
                pass
        import report_anchor
        ledger = ledger_path(root)
        vr = report_anchor.verify_record(receipt, seal_path, ledger)
        if vr.get("ok"):
            return {"ok": True, "anchor_state": "unanchored", "anchored": False,
                    "anchor_level": "local_ledger", "external_trusted": False,
                    "delivery_state": "sealed_unanchored",
                    "local_only": True, "limitation": report_anchor.LOCAL_LEDGER_LIMITATION}
        return {"ok": False, "anchor_state": vr.get("anchor_state") or "mismatch",
                "anchored": False, "anchor_level": "local_ledger",
                "external_trusted": False, "delivery_state": "invalid",
                "errors": [str(vr.get("errors") or vr.get("status") or "anchor verify failed")],
                "anchor_status": vr.get("status")}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "anchor_state": "unavailable", "anchored": False,
                "external_trusted": False, "delivery_state": "invalid",
                "errors": [f"锚校验异常：{type(exc).__name__}: {exc}"]}
