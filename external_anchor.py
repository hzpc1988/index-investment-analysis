# -*- coding: utf-8 -*-
"""v447 外部可信锚：受管 CI（GitHub Actions）签名回执 + 外部信任公钥校验。

信任边界：
* 签名私钥只存在于受管 CI 的仓库 Secret（IIA_ANCHOR_SIGNING_KEY），本地只有
  allowed_signers 公钥；本机同权进程无法伪造新的 issued/revoked 记录。
* 每次签发触发受管 CI，运行日志/artifact 是独立 append-only 外部记录；本地
  ``atlas_v3_signed_ledger.jsonl`` 只是回执缓存与当前指针，可在线向 GitHub
  API 复核 run id / conclusion / head_sha。
* 只有本机 append-only ledger（无 CI 签名）仍是 unanchored，不能冒充本锚。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Any

import report_contract as C

NAMESPACE = "iia-anchor"
DEFAULT_SIGNER = "iia-release@github-actions"
ANCHOR_TYPES = ("github_ci_signed", "signed_receipt")


class ExternalAnchorError(RuntimeError):
    pass


def signers_path(root: pathlib.Path) -> pathlib.Path:
    env = os.environ.get("IIA_ANCHOR_ALLOWED_SIGNERS", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    return (pathlib.Path(root).resolve() / "docs" / "anchor_allowed_signers").resolve()


def signed_ledger_path(root: pathlib.Path) -> pathlib.Path:
    env = os.environ.get("IIA_ANCHOR_SIGNED_LEDGER", "").strip()
    if env:
        return pathlib.Path(env).expanduser().resolve()
    return (pathlib.Path(root).resolve().parent / ".iia_anchor" / "atlas_v3_signed_ledger.jsonl").resolve()


def ci_config(root: pathlib.Path) -> dict[str, Any] | None:
    env_repo = os.environ.get("IIA_CI_ANCHOR_REPO", "").strip()
    if env_repo:
        return {"provider": "github_actions", "repo": env_repo,
                "workflow": os.environ.get("IIA_CI_ANCHOR_WORKFLOW", "anchor.yml"),
                "ref": os.environ.get("IIA_CI_ANCHOR_REF", "main"),
                "online_verify": os.environ.get("IIA_ANCHOR_VERIFY_ONLINE", "0") == "1"}
    cfg = pathlib.Path(root).resolve().parent / ".iia_anchor" / "ci_anchor_config.json"
    if cfg.is_file():
        try:
            obj = json.loads(cfg.read_text(encoding="utf-8"))
            if isinstance(obj, dict) and obj.get("repo") and obj.get("workflow"):
                return obj
        except Exception:  # noqa: BLE001
            pass
    return None


def canonical_record_bytes(record: dict[str, Any]) -> bytes:
    return C.canonical_json(record).encode("utf-8")


def _ssh_keygen() -> str:
    exe = shutil.which("ssh-keygen")
    if not exe:
        raise ExternalAnchorError("未找到 ssh-keygen，无法签名/验签")
    return exe


def sign_record(key_path: str | os.PathLike[str], record: dict[str, Any], *,
                signer: str = DEFAULT_SIGNER) -> dict[str, Any]:
    """用外部 SSH 私钥签名规范记录；返回可 JSON 序列化的 signature 对象。"""
    key = str(pathlib.Path(key_path).expanduser().resolve())
    data = canonical_record_bytes(record)
    with tempfile.TemporaryDirectory(prefix="iia-sign-") as td:
        msg = pathlib.Path(td) / "record.canonical.json"
        msg.write_bytes(data)
        proc = subprocess.run(
            [_ssh_keygen(), "-Y", "sign", "-f", key, "-n", NAMESPACE, "-O", "hashalg=sha256", str(msg)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if proc.returncode != 0:
            raise ExternalAnchorError("ssh-keygen 签名失败：" + (proc.stderr or proc.stdout)[-300:])
        sig_path = pathlib.Path(str(msg) + ".sig")
        sig = sig_path.read_text(encoding="utf-8")
    return {"alg": "ssh-ed25519", "namespace": NAMESPACE, "signer": signer,
            "signature": sig, "signed_payload_sha256": C.sha256_bytes(data)}


def verify_record_signature(record: dict[str, Any], signature: Any,
                            trusted: pathlib.Path) -> tuple[bool, str]:
    if not isinstance(signature, dict):
        return False, "signature 不是对象"
    if signature.get("namespace") != NAMESPACE or signature.get("signer") != DEFAULT_SIGNER:
        return False, "signature namespace/signer 非预期"
    sig_text = signature.get("signature")
    if not isinstance(sig_text, str) or "BEGIN SSH SIGNATURE" not in sig_text:
        return False, "signature 文本非法"
    if signature.get("signed_payload_sha256") != C.sha256_bytes(canonical_record_bytes(record)):
        return False, "签名载荷摘要不符"
    if not trusted.is_file():
        return False, f"信任公钥文件不存在：{trusted}"
    with tempfile.TemporaryDirectory(prefix="iia-verify-") as td:
        sigf = pathlib.Path(td) / "record.sig"
        sigf.write_text(sig_text, encoding="utf-8")
        try:
            proc = subprocess.run(
                [_ssh_keygen(), "-Y", "verify", "-f", str(trusted),
                 "-I", str(signature.get("signer")), "-n", NAMESPACE, "-s", str(sigf)],
                input=canonical_record_bytes(record), capture_output=True, timeout=30)
        except Exception as exc:  # noqa: BLE001
            return False, f"ssh-keygen 验签异常：{type(exc).__name__}: {exc}"
        if proc.returncode != 0:
            return False, "ssh-keygen 验签失败（签名/公钥不匹配）"
    return True, "ok"


def build_receipt(record: dict[str, Any], signature: dict[str, Any], *,
                  anchor_type: str = "github_ci_signed",
                  ci: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "schema": "iia-anchor-receipt/1",
        "anchor_type": anchor_type,
        "record": record,
        "signature": signature,
        "ci": ci or {},
    }


def read_signed_ledger(root: pathlib.Path, *, verify_all: bool = True,
                       trusted: pathlib.Path | None = None,
                       cache: dict | None = None) -> list[dict[str, Any]]:
    path = signed_ledger_path(root)
    if not path.is_file():
        return []
    trusted = trusted or signers_path(root)
    _cache_key = None
    if cache is not None:
        try:
            st = path.stat()
            _cache_key = (str(path.resolve()), str(trusted.resolve()), st.st_mtime_ns,
                          st.st_size, bool(verify_all))
            if _cache_key in cache:
                return cache[_cache_key]
        except OSError:
            _cache_key = None
    out: list[dict[str, Any]] = []
    last_seq = 0
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            receipt = json.loads(line)
        except Exception as exc:  # noqa: BLE001
            raise ExternalAnchorError(f"签名账本第 {i} 行不可解析：{type(exc).__name__}") from exc
        if not isinstance(receipt, dict) or receipt.get("anchor_type") not in ANCHOR_TYPES:
            raise ExternalAnchorError(f"签名账本第 {i} 行 anchor_type 非法")
        rec = receipt.get("record")
        if not isinstance(rec, dict) or rec.get("state") not in ("issued", "revoked", "superseded"):
            raise ExternalAnchorError(f"签名账本第 {i} 行 record 非法")
        seq = rec.get("anchor_seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq != last_seq + 1:
            raise ExternalAnchorError(f"签名账本第 {i} 行 anchor_seq 不连续（期望 {last_seq + 1}）")
        if verify_all:
            ok, why = verify_record_signature(rec, receipt.get("signature"), trusted)
            if not ok:
                raise ExternalAnchorError(f"签名账本第 {i} 行验签失败：{why}")
        last_seq = seq
        out.append(receipt)
    if cache is not None and _cache_key is not None:
        cache[_cache_key] = out
    return out


def replay_current(receipts: list[dict[str, Any]], report_key: str) -> dict[str, Any] | None:
    """回放已签名账本：新 issued 隐含替代旧代；revoked 清空当前。"""
    active: dict[str, dict[str, Any]] = {}
    for receipt in receipts:
        rec = receipt.get("record") or {}
        key = rec.get("report_key")
        if not isinstance(key, str):
            continue
        if rec.get("state") == "issued":
            old = active.get(key)
            if old is not None and rec.get("replaces_seal_sha256") not in (None, old.get("seal_sha256")):
                raise ExternalAnchorError(f"{key} 新代 replaces 与当前有效代不一致")
            active[key] = rec
        elif rec.get("state") == "revoked":
            old = active.get(key)
            if old is not None and old.get("generation_id") == rec.get("generation_id") \
                    and old.get("seal_sha256") == rec.get("seal_sha256"):
                active.pop(key, None)
            else:
                raise ExternalAnchorError(f"{key} 撤销目标不是当前有效代")
    return active.get(report_key)


def append_signed_ledger(root: pathlib.Path, receipt: dict[str, Any], *, trusted: pathlib.Path | None = None) -> None:
    rec = receipt.get("record") or {}
    ok, why = verify_record_signature(rec, receipt.get("signature"), trusted or signers_path(root))
    if not ok:
        raise ExternalAnchorError("拒绝写入未通过验签的回执：" + why)
    path = signed_ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = read_signed_ledger(root, verify_all=True, trusted=trusted or signers_path(root))
    last = int((existing[-1].get("record") or {}).get("anchor_seq", 0)) if existing else 0
    if rec.get("anchor_seq") != last + 1:
        raise ExternalAnchorError(f"anchor_seq 必须连续递增：期望 {last + 1}，收到 {rec.get('anchor_seq')}")
    with path.open("ab") as f:
        f.write((C.canonical_json(receipt) + "\n").encode("utf-8"))
        f.flush()
        os.fsync(f.fileno())


def _verify_github_run(ci: dict[str, Any]) -> tuple[bool, str]:
    """在线复核：run 必须真实存在、成功、head_sha/标题绑定当前代。"""
    repo = ci.get("repo")
    run_id = ci.get("run_id")
    if not repo or not run_id:
        return False, "ci.repo/run_id 缺失"
    gh = shutil.which("gh")
    if not gh:
        return False, "未找到 gh CLI，无法在线复核 CI 回执"
    try:
        proc = subprocess.run(
            [gh, "api", f"repos/{repo}/actions/runs/{run_id}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except Exception as exc:  # noqa: BLE001
        return False, f"gh api 异常：{type(exc).__name__}"
    if proc.returncode != 0:
        return False, "GitHub API 查询失败"
    try:
        obj = json.loads(proc.stdout)
    except Exception:  # noqa: BLE001
        return False, "GitHub API 返回不可解析"
    if obj.get("status") != "completed" or obj.get("conclusion") != "success":
        return False, "CI run 未成功完成"
    if ci.get("head_sha") and obj.get("head_sha") != ci.get("head_sha"):
        return False, "CI run head_sha 与回执不一致"
    if ci.get("run_url") and obj.get("html_url") != ci.get("run_url"):
        return False, "CI run URL 与回执不一致"
    title = str(obj.get("display_title") or "")
    gen = str(ci.get("generation_id") or "")
    if gen and gen not in title:
        return False, "CI run 标题未绑定当前 generation_id"
    if str(obj.get("path") or "") and "anchor" not in str(obj.get("path")):
        return False, "CI run 不是 anchor workflow"
    return True, "ok"


def _latest_github_anchor_run(ci: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """v461：在线取该 report_key 的最新成功 anchor run，用于外部当前代防回滚。"""
    repo = str(ci.get("repo") or "")
    workflow = str(ci.get("workflow") or "anchor.yml")
    report_key = str(ci.get("report_key") or "")
    if not repo or not report_key:
        return None, "ci.repo/report_key 缺失"
    try:
        proc = _gh(["run", "list", "--repo", repo, "--workflow", workflow, "--limit", "100",
                    "--json", "databaseId,status,conclusion,displayTitle,createdAt,headSha,url"], timeout=30)
    except Exception as exc:  # noqa: BLE001
        return None, f"查询外部当前锚异常：{type(exc).__name__}"
    if proc.returncode != 0:
        return None, "查询外部当前锚失败"
    try:
        runs = json.loads(proc.stdout or "[]")
    except Exception:  # noqa: BLE001
        return None, "外部当前锚响应不可解析"
    prefix = f"{NAMESPACE} {report_key} "
    hits = [r for r in runs if isinstance(r, dict)
            and str(r.get("displayTitle") or "").startswith(prefix)
            and r.get("conclusion") == "success"
            and r.get("status", "completed") == "completed"]
    if not hits:
        return None, "外部无该 report_key 的成功 anchor run"
    return max(hits, key=lambda r: int(r.get("databaseId") or 0)), "ok"


def verify_receipt(root: pathlib.Path, out: pathlib.Path, seal: dict[str, Any],
                   raw: dict[str, Any], *, online: bool = True,
                   ledger_cache: dict | None = None) -> dict[str, Any]:
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    fail = {"ok": False, "anchor_state": "mismatch", "anchored": False,
            "external_trusted": True, "delivery_state": "invalid"}
    if not isinstance(raw, dict) or raw.get("anchor_type") not in ANCHOR_TYPES:
        return {**fail, "anchor_state": "invalid", "errors": ["回执 anchor_type 非法"]}
    rec = raw.get("record")
    if not isinstance(rec, dict):
        return {**fail, "errors": ["回执缺少 record"]}
    ok, why = verify_record_signature(rec, raw.get("signature"), signers_path(root))
    if not ok:
        return {**fail, "errors": [f"外部签名校验失败：{why}"]}
    # v461：类型/级别必须与签名 record 内的 anchor_level 一致，防外层未签名字段升级。
    _expected_level = "ci_signed" if raw.get("anchor_type") == "github_ci_signed" else "signed_external_key"
    if rec.get("anchor_level") != _expected_level:
        return {**fail, "anchor_state": "invalid",
                "errors": [f"回执 anchor_type={raw.get('anchor_type')} 与签名 anchor_level={rec.get('anchor_level')} 不一致"]}
    seal_path = out / C.SEAL_NAME
    try:
        seal_sha = C.sha256_file(seal_path)
    except OSError:
        return {**fail, "anchor_state": "unavailable", "errors": ["seal 不可读"]}
    if rec.get("schema") != "iia-anchor-record/1":
        return {**fail, "anchor_state": "invalid", "errors": ["锚记录 schema 非法"]}
    if rec.get("report_key") != seal.get("report_key") or rec.get("generation_id") != seal.get("generation_id"):
        return {**fail, "errors": ["锚记录 report_key/generation_id 与 seal 不一致"]}
    if rec.get("seal_sha256") != seal_sha:
        return {**fail, "errors": ["锚记录 seal_sha256 与当前 seal 字节不一致"]}
    if rec.get("state") != "issued":
        return {**fail, "anchor_state": "revoked" if rec.get("state") == "revoked" else "superseded",
                "errors": [f"当前回执 state={rec.get('state')} 不是 issued"]}
    try:
        receipts = read_signed_ledger(root, verify_all=True, cache=ledger_cache)
    except ExternalAnchorError as exc:
        return {**fail, "anchor_state": "unavailable", "errors": [str(exc)]}
    if not receipts:
        return {**fail, "anchor_state": "unavailable", "errors": ["签名账本不存在/为空"]}
    exact = next((r for r in receipts if r.get("record") == rec), None)
    if exact is None:
        return {**fail, "errors": ["该回执不在已签名账本中"]}
    try:
        cur = replay_current(receipts, str(seal.get("report_key")))
    except ExternalAnchorError as exc:
        return {**fail, "anchor_state": "rollback_suspected", "errors": [str(exc)]}
    if cur is None:
        return {**fail, "anchor_state": "revoked", "errors": ["当前代已被撤销"]}
    if cur != rec:
        if cur.get("generation_id") != rec.get("generation_id") or cur.get("seal_sha256") != rec.get("seal_sha256"):
            return {**fail, "anchor_state": "rollback_suspected",
                    "errors": ["锚当前有效代不是本回执：疑似回滚旧 generation"]}
        return {**fail, "errors": ["锚当前记录与回执不一致"]}
    ci = raw.get("ci") or {}
    online_note = "offline_signature_and_ledger_ok"
    if raw.get("anchor_type") == "github_ci_signed":
        for k in ("provider", "repo", "run_id", "head_sha", "run_url", "workflow"):
            if not ci.get(k):
                return {**fail, "errors": [f"CI 回执缺少 ci.{k}"]}
        if ci.get("provider") != "github_actions":
            return {**fail, "errors": ["不支持的 CI provider"]}
        if ci.get("report_key") != rec.get("report_key") or ci.get("generation_id") != rec.get("generation_id") \
                or ci.get("seal_sha256") != rec.get("seal_sha256"):
            return {**fail, "errors": ["ci 元数据与签名 record 不一致"]}
        offline_ok = (not online) or os.environ.get("IIA_ANCHOR_OFFLINE_OK", "").strip() == "1"
        if not offline_ok:
            ok2, why2 = _verify_github_run(ci)
            if not ok2:
                return {**fail, "anchor_state": "unavailable", "errors": [f"CI 在线复核失败：{why2}"]}
            latest, why3 = _latest_github_anchor_run(ci)
            if latest is None:
                return {**fail, "anchor_state": "unavailable", "errors": [f"外部当前锚不可用：{why3}"]}
            title = str(latest.get("displayTitle") or "")
            if rec.get("generation_id") not in title or str(rec.get("seal_sha256") or "")[:12] not in title:
                return {**fail, "anchor_state": "rollback_suspected",
                        "errors": ["外部最新 anchor run 不是本回执代（疑似整包回滚/账本截断）"]}
            online_note = "github_run_online_verified+external_current_checked"
        else:
            online_note = "offline_signature_and_ledger_ok_explicit_override"
    elif raw.get("ci"):
        return {**fail, "anchor_state": "invalid", "errors": ["signed_receipt 不得携带 ci 元数据"]}
    if not online:
        return {"ok": True, "anchor_state": "unanchored", "anchored": False,
                "online_checked": False,
                "anchor_level": "ci_signed" if raw.get("anchor_type") == "github_ci_signed" else "signed_external_key",
                "external_trusted": True, "local_only": False,
                "delivery_state": "sealed_unanchored", "anchor_type": raw.get("anchor_type"),
                "anchor_seq": rec.get("anchor_seq"), "release_id": rec.get("release_id"),
                "verification": "offline_signature_and_ledger_ok_online_not_checked", "errors": [],
                "limitation": "离线只验了签名回执与签名账本/当前代回放，未做 GitHub 在线当前代复核；"
                              "不得据此宣称已锚定或防整包回滚。"}
    return {"ok": True, "anchor_state": "anchored", "anchored": True,
            "online_checked": True,
            "anchor_level": "ci_signed" if raw.get("anchor_type") == "github_ci_signed" else "signed_external_key",
            "external_trusted": True, "local_only": False,
            "delivery_state": "sealed_anchored", "anchor_type": raw.get("anchor_type"),
            "anchor_seq": rec.get("anchor_seq"), "release_id": rec.get("release_id"),
            "verification": online_note, "errors": [],
            "limitation": ("" if raw.get("anchor_type") == "github_ci_signed" else
                           "signed_receipt 由发布工作站仓外独立密钥签名并固定公钥信任根；"
                           "不等同受管 CI/可信时间，不能抵御同机同权窃取私钥或整体重放。")}


def _gh(args: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    gh = shutil.which("gh")
    if not gh:
        raise ExternalAnchorError("未找到 gh CLI")
    proc = subprocess.run([gh, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    if proc.returncode != 0:
        raise ExternalAnchorError("gh 命令失败：" + (proc.stderr or proc.stdout)[-500:])
    return proc


def anchor_via_github(root: pathlib.Path, out: pathlib.Path, seal: dict[str, Any],
                      cfg: dict[str, Any]) -> dict[str, Any]:
    """触发受管 CI 签名，下载并验签回执，写入本地已签名账本缓存。"""
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    repo = str(cfg.get("repo") or "")
    workflow = str(cfg.get("workflow") or "anchor.yml")
    ref = str(cfg.get("ref") or "main")
    if not repo:
        raise ExternalAnchorError("CI 锚缺少 repo 配置")
    trusted = signers_path(root)
    if not trusted.is_file():
        raise ExternalAnchorError(f"缺少 trust allowed_signers：{trusted}")
    existing = read_signed_ledger(root, verify_all=True, trusted=trusted)
    last_seq = int((existing[-1].get("record") or {}).get("anchor_seq", 0)) if existing else 0
    seq = last_seq + 1
    key = str(seal.get("report_key") or "")
    try:
        cur = replay_current(existing, key)
    except ExternalAnchorError:
        cur = None
    replaces = str(cur.get("seal_sha256")) if isinstance(cur, dict) else ""
    release_id = f"release-{seq:08d}-{uuid.uuid4().hex[:12]}"
    seal_sha = C.sha256_file(out / C.SEAL_NAME)
    # 记录触发前已有 run，忽略历史同标题 run。
    runs_before = set()
    try:
        obj = json.loads(_gh(["run", "list", "--repo", repo, "--workflow", workflow, "--limit", "30",
                              "--json", "databaseId,status,conclusion,headSha,displayTitle,createdAt,url"]).stdout or "[]")
        runs_before = {str(r.get("databaseId")) for r in obj if isinstance(r, dict)}
    except Exception:  # noqa: BLE001
        runs_before = set()
    fields = {
        "report_key": key, "generation_id": str(seal.get("generation_id") or ""),
        "seal_sha256": seal_sha, "anchor_seq": str(seq), "release_id": release_id,
        "replaces_seal_sha256": replaces, "reason": "atlas final report issued (auditor-sealed)",
    }
    cmd = ["workflow", "run", workflow, "--repo", repo, "--ref", ref]
    for k, v in fields.items():
        cmd += ["-f", f"{k}={v}"]
    _gh(cmd, timeout=60)
    deadline = time.time() + float(cfg.get("wait_seconds", 240))
    run: dict[str, Any] | None = None
    while time.time() < deadline:
        time.sleep(4)
        try:
            obj = json.loads(_gh(["run", "list", "--repo", repo, "--workflow", workflow, "--limit", "30",
                                  "--json", "databaseId,status,conclusion,headSha,displayTitle,createdAt,url"]).stdout or "[]")
        except Exception:  # noqa: BLE001
            continue
        for r in obj:
            if not isinstance(r, dict) or str(r.get("databaseId")) in runs_before:
                continue
            title = str(r.get("displayTitle") or "")
            if fields["generation_id"] in title and seal_sha[:12] in title:
                run = r
                break
        if run is not None and run.get("status") == "completed":
            break
    if run is None:
        raise ExternalAnchorError("未在等待窗口内找到本次 CI anchor run")
    if run.get("conclusion") != "success":
        raise ExternalAnchorError(f"CI anchor run 未成功：{run.get('conclusion')}")
    art_name = f"iia-anchor-{fields['generation_id']}"
    with tempfile.TemporaryDirectory(prefix="iia-ci-art-") as td:
        _gh(["run", "download", str(run.get("databaseId")), "--repo", repo,
             "--name", art_name, "--dir", td], timeout=120)
        receipt_file = pathlib.Path(td) / "anchor_receipt.json"
        if not receipt_file.is_file():
            raise ExternalAnchorError("CI artifact 缺少 anchor_receipt.json")
        receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    rec = receipt.get("record") if isinstance(receipt, dict) else None
    if not isinstance(rec, dict):
        raise ExternalAnchorError("CI 回执缺少 record")
    ok, why = verify_record_signature(rec, receipt.get("signature"), trusted)
    if not ok:
        raise ExternalAnchorError("CI 回执外部验签失败：" + why)
    want = {"report_key": key, "generation_id": fields["generation_id"],
            "seal_sha256": seal_sha, "anchor_seq": seq, "release_id": release_id,
            "replaces_seal_sha256": replaces or None}
    for k, v in want.items():
        if rec.get(k) != v:
            raise ExternalAnchorError(f"CI 回执字段 {k} 与本次请求不一致")
    if rec.get("state") != "issued":
        raise ExternalAnchorError("CI 回执 state 不是 issued")
    ci = receipt.setdefault("ci", {})
    if not isinstance(ci, dict):
        raise ExternalAnchorError("CI 回执 ci 字段非法")
    ci.setdefault("provider", "github_actions")
    ci.setdefault("repo", repo)
    ci.setdefault("run_id", run.get("databaseId"))
    ci.setdefault("head_sha", run.get("headSha"))
    ci.setdefault("run_url", run.get("url"))
    ci.setdefault("workflow", workflow)
    ci.setdefault("generation_id", fields["generation_id"])
    if str(ci.get("run_id")) != str(run.get("databaseId")):
        raise ExternalAnchorError("CI 回执 run_id 与查询到的 run 不一致")
    append_signed_ledger(root, receipt, trusted=trusted)
    receipt_path = out / C.ANCHOR_RECEIPT_NAME
    if receipt_path.exists():
        C.set_readonly(receipt_path, False)
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                            encoding="utf-8", newline="\n")
    C.set_readonly(receipt_path, True)
    return {"ok": True, "anchor_state": "anchored", "anchored": True,
            "anchor_level": "ci_signed", "external_trusted": True,
            "delivery_state": "sealed_anchored", "anchor_type": receipt.get("anchor_type"),
            "anchor_seq": seq, "release_id": release_id,
            "ci": {k: ci.get(k) for k in ("provider", "repo", "run_id", "head_sha", "run_url", "workflow")}}


def anchor_via_local_key(root: pathlib.Path, out: pathlib.Path, seal: dict[str, Any],
                         cfg: dict[str, Any]) -> dict[str, Any]:
    """受管 CI 不可用时的可信签名回执：私钥在仓外独立文件，公钥固定在 allowed_signers。

    仍写同一已签名 append-only 账本（与 CI 回执同状态机），回执 `anchor_type=
    signed_receipt`，级别 `signed_external_key`；不得冒充 CI/可信时间锚。
    """
    root, out = pathlib.Path(root).resolve(), pathlib.Path(out).resolve()
    key_str = str(cfg.get("fallback_signing_key") or os.environ.get("IIA_ANCHOR_SIGNING_KEY_PATH") or "")
    key = pathlib.Path(key_str).expanduser().resolve()
    if not key_str or not key.is_file():
        raise ExternalAnchorError("缺少仓外签名私钥 fallback_signing_key")
    trusted = signers_path(root)
    if not trusted.is_file():
        raise ExternalAnchorError(f"缺少 trust allowed_signers：{trusted}")
    existing = read_signed_ledger(root, verify_all=True, trusted=trusted)
    last_seq = int((existing[-1].get("record") or {}).get("anchor_seq", 0)) if existing else 0
    seq = last_seq + 1
    key_name = str(seal.get("report_key") or "")
    try:
        cur = replay_current(existing, key_name)
    except ExternalAnchorError:
        cur = None
    replaces = str(cur.get("seal_sha256")) if isinstance(cur, dict) else None
    release_id = f"release-{seq:08d}-{uuid.uuid4().hex[:12]}"
    rec = {
        "schema": "iia-anchor-record/1",
        "anchor_seq": seq,
        "release_id": release_id,
        "report_key": key_name,
        "generation_id": str(seal.get("generation_id") or ""),
        "seal_sha256": C.sha256_file(out / C.SEAL_NAME),
        "state": "issued",
        "replaces_seal_sha256": replaces,
        "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "reason": "atlas final report issued (auditor-sealed; signed receipt fallback)",
        "anchor_level": "signed_external_key",
    }
    sig = sign_record(key, rec)
    receipt = build_receipt(rec, sig, anchor_type="signed_receipt", ci={})
    append_signed_ledger(root, receipt, trusted=trusted)
    receipt_path = out / C.ANCHOR_RECEIPT_NAME
    if receipt_path.exists():
        C.set_readonly(receipt_path, False)
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=1) + "\n",
                            encoding="utf-8", newline="\n")
    C.set_readonly(receipt_path, True)
    return {"ok": True, "anchor_state": "anchored", "anchored": True,
            "anchor_level": "signed_external_key", "external_trusted": True,
            "delivery_state": "sealed_anchored", "anchor_type": "signed_receipt",
            "anchor_seq": seq, "release_id": release_id,
            "limitation": ("signed_receipt 由发布工作站仓外独立密钥签名并固定公钥信任根；"
                           "不等同受管 CI/可信时间，不能抵御同机同权窃取私钥或整体重放。")}
