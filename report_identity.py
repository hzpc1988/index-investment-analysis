# -*- coding: utf-8 -*-
"""v487：atlas 报告的语义复用身份。

职责边界：
* 触发词只负责路由，不进入身份；
* 文档、论证记录、CHANGELOG、测试、性能/缓存实现、版本号不进入身份；
* 进入身份的是：输出模式 focus、日期模式、目标交易日与确认状态、输出规则版本
  （口径规约正文的版本行归一后摘要）、当前审计 checker 摘要、输出参数、数据缓存
  指纹与候选 B 当前有效快照内容。

report_identity 不读运行报告、不联网、不清理任何文件。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
from typing import Any, Mapping

IDENTITY_SCHEMA = "iia-atlas-reuse-identity/1"
#: 输出语义版本：业务判定、展示契约或输出参数语义变化时由发布人工递增；
#: 纯性能/缓存/测试/文档/清理重构不递增。
OUTPUT_RULES_REVISION = "v487-output/1"
PLAN_REL = "指数投资分析口径规约：定义-判定-应用-验证.md"
_PLAN_VERSION_LINE = re.compile(
    r"(?m)^\*\*版本\s*\d+\*\*（\d{4}-\d{2}-\d{2}）\s*$")


def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def focus_for_trigger(trigger: str | None) -> str:
    """把触发词规范化为 atlas 的输出模式；同义触发词全部映射到 all。

    “低估指数”等真正带筛选语义的词映射 low/high/both，属于输出参数，
    而不是因为字面词不同就拒绝复用。
    """
    text = str(trigger or "")
    if "低估高估" in text or "高估低估" in text:
        return "both"
    if "低估" in text:
        return "low"
    if "高估" in text:
        return "high"
    return "all"


def normalized_plan_sha256(root: pathlib.Path) -> str:
    """口径规约正文摘要；版本行归一，版本号/日期变化不使规则身份失效。"""
    p = pathlib.Path(root) / PLAN_REL
    if not p.is_file():
        return "missing"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return "missing"
    normalized = _PLAN_VERSION_LINE.sub("**版本 <normalized>**（<date>）", text, count=1)
    return _sha(normalized.encode("utf-8"))


def output_params(root: pathlib.Path | None = None) -> dict[str, Any]:
    """只含真正影响输出的参数；排除 screen.PARAMS.rule_version（源码 AST 指纹）。"""
    _ = root
    import screen as _screen
    from stats import percentile as _percentile
    import distribution as _distribution
    screen_params = {k: v for k, v in dict(_screen.PARAMS).items() if k != "rule_version"}
    dist_params = {
        "window": int(_percentile.WINDOW),
        "zones": list(_distribution.ZONES),
        "market_scope": str(_distribution.MARKET_SCOPE),
        "tail_policy": str(_distribution.TAIL_POLICY),
        "axis_source": str(_distribution.AXIS_SOURCE_VALID_VOTES),
        "date_axis_policy": str(_distribution.DATE_AXIS_POLICY),
    }
    return {"screen": screen_params, "distribution": dist_params}


def _candidate_b_content_hash(obj: Mapping[str, Any]) -> str:
    """候选 B 快照的有效内容摘要：不含抓取时间戳与原始抓取字节清单。"""
    volatile = {"fetched_at", "raw_sha256", "canonical_payload_sha256"}
    body = {k: v for k, v in obj.items() if k not in volatile}
    return _sha(canonical_json(body))


def candidate_b_identity(root: pathlib.Path, target_date: str | None = None) -> dict[str, Any]:
    """目标日实际生效的候选 B 快照内容身份；只读，不刷新、不写盘。

    * 当前快照覆盖目标日 → 只取当前快照内容摘要；
    * 目标日早于当前快照 → 取同目标日的历史归档快照摘要；
    * 不把 history 目录中与目标日无关的文件、fetched_at、raw_sha256、
      canonical_payload_sha256 计入身份：抓取时间噪声不改变报告语义。
    """
    base = pathlib.Path(root) / "cache" / "candidate_b"
    root_p = pathlib.Path(root)
    out: dict[str, Any] = {"present": False, "as_of": "", "content_sha256": ""}
    try:
        gate_path = root_p / "docs" / "p1b0_candidate_b_feasibility.json"
        if not gate_path.is_file():
            # 测试/隔离夹具可能只复制缓存，不复制 gate；仍允许按快照本身内容识别。
            gate_path = None

        def _load(p: pathlib.Path, gp: pathlib.Path | None) -> dict[str, Any] | None:
            try:
                if not p.is_file():
                    return None
                obj = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(obj, dict):
                    return None
                if gp is not None:
                    if not gp.is_file():
                        return None
                    gate = json.loads(gp.read_text(encoding="utf-8"))
                    import candidate_b as _cb
                    if not _cb._snapshot_valid(obj) or not _cb._gate_matches(obj, gate):
                        return None
                return obj
            except Exception:  # noqa: BLE001
                return None

        p = base / "cn.json"
        obj = _load(p, gate_path)
        if obj is not None:
            as_of = str((((obj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
            if target_date is None or as_of == str(target_date)[:10]:
                return {
                    "present": True,
                    "as_of": as_of,
                    "content_sha256": _candidate_b_content_hash(obj),
                }
        if target_date is not None:
            day = str(target_date)[:10]
            hd = base / "history"
            hp = hd / f"cn_{day}.json"
            hgp = hd / f"cn_{day}.gate.json"
            hobj = _load(hp, hgp if gate_path is not None else None)
            if hobj is not None:
                as_of = str((((hobj.get("coverage") or {}).get("cn") or {}).get("as_of")) or "")[:10]
                if as_of == day:
                    return {
                        "present": True,
                        "as_of": as_of,
                        "content_sha256": _candidate_b_content_hash(hobj),
                    }
    except Exception:  # noqa: BLE001
        pass
    return out


def build_identity(root: pathlib.Path, targets: Mapping[str, Any] | None,
                   cache_fp: str, *, focus: str = "all",
                   date_mode: str = "latest", target_confirmed: bool = True,
                   output_rules_revision: str | None = None,
                   plan_rules_sha256: str | None = None,
                   checker_sha256: str | None = None,
                   include_candidate_b: bool = True) -> dict[str, Any]:
    import report_contract as C
    root = pathlib.Path(root)
    payload: dict[str, Any] = {
        "schema": IDENTITY_SCHEMA,
        "profile": "atlas",
        "focus": str(focus or "all"),
        "date_mode": str(date_mode or "latest"),
        "targets": {str(k): str(v) for k, v in sorted((targets or {}).items())},
        "target_confirmed": bool(target_confirmed),
        "output_rules_revision": str(output_rules_revision or OUTPUT_RULES_REVISION),
        "plan_rules_sha256": (plan_rules_sha256
                              if plan_rules_sha256 is not None
                              else normalized_plan_sha256(root)),
        "checker_sha256": (checker_sha256 if checker_sha256 is not None
                           else C.checker_sha256(root)),
        "output_params": output_params(root),
        "cache_fingerprint": str(cache_fp or ""),
    }
    if include_candidate_b:
        _cn_target = None
        try:
            if isinstance(targets, Mapping) and targets.get("cn") is not None:
                _cn_target = str(targets.get("cn"))[:10]
        except Exception:  # noqa: BLE001
            _cn_target = None
        payload["candidate_b"] = candidate_b_identity(root, _cn_target)
    return payload


def identity_build_id(identity: Mapping[str, Any]) -> str:
    body = {k: v for k, v in identity.items() if k != "build_id"}
    return _sha(canonical_json(body))[:12]


def with_build_id(identity: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(identity)
    out["build_id"] = identity_build_id(out)
    return out


def identities_match(stored: Mapping[str, Any] | None,
                     current: Mapping[str, Any] | None) -> bool:
    if not isinstance(stored, Mapping) or not isinstance(current, Mapping):
        return False
    # build_id 只是构建标签（子进程运行期间缓存写入会使最终指纹与子进程
    # build_id 派生时的指纹不同）；复用身份比较不包含 build_id。
    a = {k: v for k, v in dict(stored).items() if k != "build_id"}
    b = {k: v for k, v in dict(current).items() if k != "build_id"}
    return canonical_json(a) == canonical_json(b)


def now_local() -> dt.datetime:
    return dt.datetime.now().astimezone()
