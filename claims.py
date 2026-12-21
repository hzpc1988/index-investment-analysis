# -*- coding: utf-8 -*-
"""v3.0 状态与 claims 的唯一映射、生成及对账（纯函数、标准库）。

本模块只处理“对外怎么称呼、计数是什么、各展示面是否对得上”，不重新计算
选指结果，也不读取文件/网络。调用方负责把 ``results.json``、HTML、CSV、
Markdown 读成字符串或 mapping 后传入。

规范要点：

* 内部 decision 只允许 ``selected / rejected / unjudged``；
* 对外主标签：``入选 / 否决 / 资料不全``，``可投候选`` 仅作为 selected
  的同义标签被识别；“未判定”只是解释性动作词，永远不是状态标签；
* canonical claims 是下列字段的单一快照：version、build_id、report_date、
  data_cutoff、counts、thresholds、tags（以及可选的别名/解释词声明）。

对账函数统一返回 ``list[str]``：空列表表示通过，非空列表是可直接展示/阻断
的问题说明。需要抛异常的调用方可使用 ``require_consistent``。
"""
from __future__ import annotations

import copy
import csv
import datetime as dt
import hashlib
import html as html_lib
import io
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from html.parser import HTMLParser
from typing import Any

__all__ = [
    "CLAIMS_SCHEMA",
    "STATUS_KEYS",
    "COUNT_KEYS",
    "STATUS_LABELS",
    "STATUS_ALIASES",
    "EXPLANATORY_ONLY_TERMS",
    "THRESHOLD_KEYS",
    "COUNT_LABELS",
    "CSV_COUNT_FILES",
    "HTML_REQUIRED_CLAIMS",
    "ClaimsError",
    "ClaimsConsistencyError",
    "status_key_from_label",
    "status_label",
    "is_explanatory_only",
    "counts_from_rows",
    "counts_from_results",
    "thresholds_from_params",
    "claims_from_results",
    "claims_issues",
    "validate_claims",
    "canonical_json",
    "claims_sha256",
    "claim_value",
    "claim_html",
    "render_claim_summary_html",
    "extract_html_claims",
    "reconcile_html_claims",
    "count_csv_rows",
    "reconcile_csv_counts",
    "render_markdown_summary",
    "parse_markdown_counts",
    "reconcile_markdown_counts",
    "reconcile_surfaces",
    "require_consistent",
]


CLAIMS_SCHEMA = "iia.claims/1"
STATUS_KEYS: tuple[str, ...] = ("selected", "rejected", "unjudged")
COUNT_KEYS: tuple[str, ...] = ("total", "selected", "rejected", "unjudged", "judged")

#: 唯一对外主标签。不得在此加入“未判定”。
STATUS_LABELS: dict[str, str] = {
    "selected": "入选",
    "rejected": "否决",
    "unjudged": "资料不全",
}

#: 已明确允许的同义标签；只保留 v3.0 承认的 selected 同义词。
STATUS_ALIASES: dict[str, tuple[str, ...]] = {
    "selected": ("可投候选",),
    "rejected": (),
    "unjudged": (),
}

#: 这些词只能出现在解释性动作/正文说明中，不能充当状态或计数标签。
EXPLANATORY_ONLY_TERMS: tuple[str, ...] = ("未判定",)

#: 功能二当前决定结论的阈值；canonical claims 至少必须携带这些键。
THRESHOLD_KEYS: tuple[str, ...] = (
    "low_zone",
    "zone_gate_low",
    "zone_gate_high",
    "max_quarters",
    "current_window",
    "etf_size_min_yi",
    "min_low_metrics",
    "trade_cost",
    "require_c5_fin_growth",
)

COUNT_LABELS: dict[str, str] = {
    "total": "总数",
    "selected": "入选",
    "rejected": "否决",
    "unjudged": "资料不全",
    "judged": "判定",
}

CSV_COUNT_FILES: dict[str, str] = {
    "selected": "selected.csv",
    "rejected": "rejected.csv",
    "unjudged": "unjudged.csv",
}

#: HTML 摘要中必须标出的 counts data-claim；judged 如有标记也会被核对。
HTML_REQUIRED_CLAIMS: tuple[str, ...] = (
    "counts.total",
    "counts.selected",
    "counts.rejected",
    "counts.unjudged",
)

_STATUS_LOOKUP: dict[str, str] = {
    label: key
    for key in STATUS_KEYS
    for label in (STATUS_LABELS[key], *STATUS_ALIASES[key])
}

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_COMPACT_DATE_RE = re.compile(r"^\d{8}$")
_COUNT_RE = re.compile(r"-?\d[\d,]*")

# 当前选指报告摘要的最小兼容格式：
#   本次 557 只：判定 555（入选 26 / 否决 529）、资料不全 2。
# 也接受旧版的「（其中规模未核实 0）」尾注，但不接受把“未判定”当状态。
_MD_COUNTS_RE = re.compile(
    r"本次\s*(?P<total>\d[\d,]*)\s*只\s*[：:]\s*"
    r"(?:判定\s*(?P<judged>\d[\d,]*)\s*[（(]\s*)?"
    r"(?P<selected_label>入选|可投候选)\s*(?P<selected>\d[\d,]*)\s*[/／、]\s*"
    r"否决\s*(?P<rejected>\d[\d,]*)\s*[）)]?\s*"
    r"[、,，]\s*资料不全\s*(?P<unjudged>\d[\d,]*)"
)


class ClaimsError(ValueError):
    """claims 输入/引用无效（不是“展示面不一致”，而是无法建立 claims）。"""


class ClaimsConsistencyError(ClaimsError):
    """对账发现一个或多个不一致，供调用方作为硬失败抛出。"""

    def __init__(self, issues: Iterable[str]):
        self.issues = tuple(str(x) for x in issues if str(x))
        super().__init__("claims 不一致：" + "；".join(self.issues))


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_iso_date(value: Any) -> bool:
    if not isinstance(value, str) or not _ISO_DATE_RE.match(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _normalise_date(value: Any, field: str) -> str:
    if isinstance(value, dt.datetime):
        value = value.date()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, str):
        text = value.strip()
        if _COMPACT_DATE_RE.match(text):
            text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
        if _is_iso_date(text):
            return text
    raise ClaimsError(f"{field} 必须是 YYYY-MM-DD 日期，实际为 {value!r}")


def _normalise_version(value: Any) -> str:
    if value is None or isinstance(value, bool):
        raise ClaimsError("version 不能为空")
    text = str(value).strip()
    if text[:1] in ("v", "V"):
        text = text[1:].strip()
    if not text:
        raise ClaimsError("version 不能为空")
    return text


def _normalise_build_id(value: Any) -> str:
    if value is None or isinstance(value, bool):
        raise ClaimsError("build_id 不能为空")
    text = str(value).strip()
    if not text:
        raise ClaimsError("build_id 不能为空")
    return text


def status_key_from_label(label: Any) -> str | None:
    """把对外主标签/已允许的同义词还原为内部 decision。

    “未判定”不在允许表中，返回 ``None``；它只能作为解释性动作词使用。
    """
    if not isinstance(label, str):
        return None
    return _STATUS_LOOKUP.get(label.strip())


def status_label(key: str) -> str:
    """内部 decision 的唯一对外主标签；未知/历史键直接报错。"""
    if key not in STATUS_LABELS:
        raise KeyError(f"未知状态键：{key!r}")
    return STATUS_LABELS[key]


def is_explanatory_only(text: Any) -> bool:
    """是否只能作解释性动作词（不是状态标签）。"""
    return isinstance(text, str) and text.strip() in EXPLANATORY_ONLY_TERMS


def counts_from_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """仅从 rows 的 status 计数；遇到未知/历史状态立即报错。"""
    if rows is None or isinstance(rows, (str, bytes, Mapping)):
        raise ClaimsError("rows 必须是行 mapping 的序列")
    try:
        iterator = iter(rows)
    except TypeError as exc:
        raise ClaimsError("rows 必须是行 mapping 的序列") from exc
    counts = {key: 0 for key in STATUS_KEYS}
    total = 0
    for i, row in enumerate(iterator):
        if not isinstance(row, Mapping):
            raise ClaimsError(f"rows[{i}] 不是 mapping")
        status = row.get("status")
        if status not in STATUS_KEYS:
            raise ClaimsError(
                f"rows[{i}].status={status!r} 不在 v3.0 decision 集合 "
                f"{STATUS_KEYS} 内"
            )
        counts[status] += 1
        total += 1
    return {
        "total": total,
        "selected": counts["selected"],
        "rejected": counts["rejected"],
        "unjudged": counts["unjudged"],
        "judged": counts["selected"] + counts["rejected"],
    }


def counts_from_results(results: Mapping[str, Any]) -> dict[str, int]:
    """从 results.json 的 rows 重新计数，并核对它自带的 counts。

    不信任 ``results.counts`` 的孤证：所有 v3.0 计数必须能从 rows 重算并完全
    相等。``size_unknown`` 是旧状态，若仍非 0 则拒绝生成 canonical claims。
    """
    if not isinstance(results, Mapping):
        raise ClaimsError("results 必须是 mapping")
    rows = results.get("rows")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise ClaimsError("results.rows 必须是序列")
    derived = counts_from_rows(rows)
    supplied = results.get("counts")
    if not isinstance(supplied, Mapping):
        raise ClaimsError("results.counts 缺失或不是 mapping")
    issues: list[str] = []
    for key in ("total", "selected", "rejected", "unjudged"):
        if key not in supplied:
            issues.append(f"counts.{key} 缺失")
        elif not _is_count(supplied[key]):
            issues.append(f"counts.{key} 不是非负整数：{supplied[key]!r}")
        elif supplied[key] != derived[key]:
            issues.append(f"counts.{key}={supplied[key]} != rows 重算 {derived[key]}")
    if "judged" in supplied:
        if not _is_count(supplied["judged"]):
            issues.append(f"counts.judged 不是非负整数：{supplied['judged']!r}")
        elif supplied["judged"] != derived["judged"]:
            issues.append(
                f"counts.judged={supplied['judged']} != rows 重算 {derived['judged']}"
            )
    size_unknown = supplied.get("size_unknown", 0)
    if size_unknown not in (0, None):
        issues.append(
            f"counts.size_unknown={size_unknown!r} 是 v3.0 之外的历史状态，"
            "不能生成 canonical claims"
        )
    if issues:
        raise ClaimsError("results.counts 与 rows 不一致：" + "；".join(issues))
    return derived


def thresholds_from_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """抽取 canonical 阈值；只取 THRESHOLD_KEYS，按固定顺序深拷贝。"""
    if params is None:
        return {}
    if not isinstance(params, Mapping):
        raise ClaimsError("params 必须是 mapping")
    return {key: copy.deepcopy(params[key]) for key in THRESHOLD_KEYS if key in params}


def _normalise_thresholds(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ClaimsError("thresholds 必须是 mapping")
    ordered: dict[str, Any] = {}
    for key in THRESHOLD_KEYS:
        if key in raw:
            ordered[key] = copy.deepcopy(raw[key])
    for key in sorted(k for k in raw if k not in ordered):
        ordered[str(key)] = copy.deepcopy(raw[key])
    return ordered


def _tag_map() -> dict[str, str]:
    return {key: STATUS_LABELS[key] for key in STATUS_KEYS}


def _tag_alias_map() -> dict[str, list[str]]:
    return {key: list(STATUS_ALIASES[key]) for key in STATUS_KEYS}


def claims_from_results(
    results: Mapping[str, Any],
    version: Any = None,
    report_date: Any = None,
    *,
    build_id: Any = None,
    thresholds: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """从 results.json 内容构造 canonical claims（纯函数，不读文件）。

    ``version`` / ``report_date`` 可由调用方显式给出；否则依次取 results 中的
    ``version`` / ``report_date``（当前 results 没有这两个字段，生产调用应显式
    传入 VERSION 与报告日期）。``thresholds`` 若非空，会覆盖 results.params 中
    同名阈值，但最终仍必须满足 THRESHOLD_KEYS 完整。
    """
    if not isinstance(results, Mapping):
        raise ClaimsError("results 必须是 mapping")
    counts = counts_from_results(results)

    if version is None:
        version = results.get("version")
    if report_date is None:
        report_date = results.get("report_date")
    if build_id is None:
        build_id = results.get("build_id")

    supplied_counts = results.get("counts")
    data_cutoff = results.get("data_cutoff")
    if data_cutoff is None and isinstance(supplied_counts, Mapping):
        data_cutoff = supplied_counts.get("data_cutoff")

    base_thresholds = thresholds_from_params(results.get("params"))
    if thresholds is not None:
        if not isinstance(thresholds, Mapping):
            raise ClaimsError("thresholds 必须是 mapping")
        base_thresholds.update(copy.deepcopy(dict(thresholds)))
    canonical_thresholds = _normalise_thresholds(base_thresholds)

    claims: dict[str, Any] = {
        "schema": CLAIMS_SCHEMA,
        "version": _normalise_version(version),
        "build_id": _normalise_build_id(build_id),
        "report_date": _normalise_date(report_date, "report_date"),
        "data_cutoff": _normalise_date(data_cutoff, "data_cutoff"),
        "counts": counts,
        "thresholds": canonical_thresholds,
        "tags": _tag_map(),
        "tag_aliases": _tag_alias_map(),
        "explanatory_only": list(EXPLANATORY_ONLY_TERMS),
    }
    validate_claims(claims)
    return claims


def claims_issues(claims: Any) -> list[str]:
    """返回 canonical claims 的全部结构/状态问题；空列表即通过。"""
    if not isinstance(claims, Mapping):
        return ["claims 必须是 mapping"]
    issues: list[str] = []

    if claims.get("schema") != CLAIMS_SCHEMA:
        issues.append(f"schema 必须为 {CLAIMS_SCHEMA!r}，实际 {claims.get('schema')!r}")
    required = (
        "version",
        "build_id",
        "report_date",
        "data_cutoff",
        "counts",
        "thresholds",
        "tags",
    )
    for key in required:
        if key not in claims:
            issues.append(f"claims.{key} 缺失")

    if "version" in claims and (
        not isinstance(claims["version"], str) or not claims["version"].strip()
    ):
        issues.append("claims.version 必须是非空字符串")
    if "build_id" in claims and (
        not isinstance(claims["build_id"], str) or not claims["build_id"].strip()
    ):
        issues.append("claims.build_id 必须是非空字符串")
    for key in ("report_date", "data_cutoff"):
        if key in claims and not _is_iso_date(claims[key]):
            issues.append(f"claims.{key} 必须是合法的 YYYY-MM-DD：{claims[key]!r}")

    counts = claims.get("counts")
    if isinstance(counts, Mapping):
        valid_core = True
        for key in ("total", "selected", "rejected", "unjudged"):
            value = counts.get(key)
            if not _is_count(value):
                issues.append(f"counts.{key} 必须是非负整数：{value!r}")
                valid_core = False
        if valid_core:
            expected_total = (
                counts["selected"] + counts["rejected"] + counts["unjudged"]
            )
            if counts["total"] != expected_total:
                issues.append(
                    f"counts.total={counts['total']} != selected+rejected+unjudged"
                    f"={expected_total}"
                )
            expected_judged = counts["selected"] + counts["rejected"]
            if "judged" in counts:
                if not _is_count(counts["judged"]):
                    issues.append(f"counts.judged 必须是非负整数：{counts['judged']!r}")
                elif counts["judged"] != expected_judged:
                    issues.append(
                        f"counts.judged={counts['judged']} != selected+rejected"
                        f"={expected_judged}"
                    )
    elif "counts" in claims:
        issues.append("claims.counts 必须是 mapping")

    thresholds = claims.get("thresholds")
    if isinstance(thresholds, Mapping):
        for key in THRESHOLD_KEYS:
            if key not in thresholds:
                issues.append(f"thresholds.{key} 缺失")
    elif "thresholds" in claims:
        issues.append("claims.thresholds 必须是 mapping")

    tags = claims.get("tags")
    if isinstance(tags, Mapping):
        for key in STATUS_KEYS:
            if tags.get(key) != STATUS_LABELS[key]:
                issues.append(
                    f"tags.{key} 必须为 {STATUS_LABELS[key]!r}，实际 {tags.get(key)!r}"
                )
        for key, value in tags.items():
            if key not in STATUS_LABELS:
                issues.append(f"tags 含未知状态键 {key!r}")
            if value in EXPLANATORY_ONLY_TERMS or is_explanatory_only(value):
                issues.append(f"tags.{key} 不得使用解释性动作词 {value!r}")
    elif "tags" in claims:
        issues.append("claims.tags 必须是 mapping")

    aliases = claims.get("tag_aliases")
    if aliases is not None:
        if not isinstance(aliases, Mapping):
            issues.append("claims.tag_aliases 必须是 mapping")
        else:
            for key in STATUS_KEYS:
                value = aliases.get(key, ())
                if (
                    not isinstance(value, (list, tuple))
                    or list(value) != list(STATUS_ALIASES[key])
                ):
                    issues.append(
                        f"tag_aliases.{key} 必须为 {list(STATUS_ALIASES[key])!r}"
                    )
    explanatory = claims.get("explanatory_only")
    if explanatory is not None:
        if (
            not isinstance(explanatory, (list, tuple))
            or list(explanatory) != list(EXPLANATORY_ONLY_TERMS)
        ):
            issues.append(f"explanatory_only 必须为 {list(EXPLANATORY_ONLY_TERMS)!r}")
    return issues


def validate_claims(claims: Any) -> None:
    """结构不合格即抛出 ClaimsError。"""
    issues = claims_issues(claims)
    if issues:
        raise ClaimsError("claims 结构不合格：" + "；".join(issues))


def canonical_json(value: Any) -> str:
    """稳定的 JSON 文本：UTF-8、sorted keys、紧凑分隔符、不允许 NaN。"""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def claims_sha256(claims: Mapping[str, Any]) -> str:
    """canonical claims 的 SHA-256，可用于 audit/seal 绑定同一份 claims。"""
    validate_claims(claims)
    return hashlib.sha256(canonical_json(claims).encode("utf-8")).hexdigest()


def claim_value(claims: Mapping[str, Any], path: str) -> Any:
    """按点分路径读取 claims，例如 ``counts.selected`` / ``version``。"""
    if not isinstance(path, str) or not path:
        raise KeyError("claim path 不能为空")
    current: Any = claims
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            raise KeyError(f"claims 缺字段/路径：{path}")
        current = current[part]
    return current


def _claim_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (str, int)):
        return str(value)
    if isinstance(value, float):
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _normalise_count_token(value: Any) -> str:
    text = str(value).strip().replace(",", "")
    return text


def claim_html(claims: Mapping[str, Any], path: str) -> str:
    """生成一个带 data-claim / data-claim-value 的可见数字或字段 span。"""
    value = claim_value(claims, path)
    text = _claim_text(value)
    attr = html_lib.escape(text, quote=True)
    key = html_lib.escape(path, quote=True)
    return f'<span data-claim="{key}" data-claim-value="{attr}">{html_lib.escape(text)}</span>'


def render_claim_summary_html(claims: Mapping[str, Any]) -> str:
    """生成带 data-claim 的计数摘要片段，可直接拼进报告 HTML。"""
    validate_claims(claims)
    tags = claims["tags"]
    labels = [
        html_lib.escape(str(COUNT_LABELS["total"])),
        html_lib.escape(str(COUNT_LABELS["judged"])),
        html_lib.escape(str(tags["selected"])),
        html_lib.escape(str(tags["rejected"])),
        html_lib.escape(str(tags["unjudged"])),
    ]
    return (
        '<div class="claim-summary" data-claim-summary="1">'
        f'{labels[0]} {claim_html(claims, "counts.total")} · '
        f'{labels[1]} {claim_html(claims, "counts.judged")}'
        f'（{labels[2]} {claim_html(claims, "counts.selected")} / '
        f'{labels[3]} {claim_html(claims, "counts.rejected")}） · '
        f'{labels[4]} {claim_html(claims, "counts.unjudged")}'
        "</div>"
    )


_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
     "meta", "param", "source", "track", "wbr"}
)


class _ClaimHTMLParser(HTMLParser):
    """只看带 data-claim 的元素；不复用生产渲染器。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, dict[str, Any] | None]] = []
        self.spans: list[tuple[str, str | None, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        key = str(d.get("data-claim") or "").strip()
        frame: dict[str, Any] | None = None
        if key:
            frame = {
                "key": key,
                "attr": d.get("data-claim-value"),
                "parts": [],
            }
        if frame is not None and tag in _VOID_TAGS:
            self.spans.append((key, d.get("data-claim-value"), ""))
            return
        if tag not in _VOID_TAGS:
            self._stack.append((tag, frame))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        key = str(d.get("data-claim") or "").strip()
        if key:
            self.spans.append((key, d.get("data-claim-value"), ""))

    def handle_data(self, data: str) -> None:
        for _tag, frame in self._stack:
            if frame is not None:
                frame["parts"].append(data)

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag:
                _tag, frame = self._stack.pop(i)
                if frame is not None:
                    self.spans.append(
                        (frame["key"], frame["attr"], "".join(frame["parts"]).strip())
                    )
                break


def _claim_token_from_span(key: str, attr: str | None, visible: str) -> str:
    if attr is not None:
        token = str(attr).strip()
        if key.startswith("counts."):
            nums = _COUNT_RE.findall(visible)
            if nums and _normalise_count_token(nums[-1]) != _normalise_count_token(token):
                raise ClaimsError(
                    f"data-claim={key!r} 的 data-claim-value={token!r} "
                    f"与可见文本 {visible!r} 不一致"
                )
            return _normalise_count_token(token)
        return token
    if key.startswith("counts."):
        nums = _COUNT_RE.findall(visible)
        if not nums:
            raise ClaimsError(f"data-claim={key!r} 缺少可见计数")
        return _normalise_count_token(nums[-1])
    return visible.strip()


def extract_html_claims(html_text: str) -> dict[str, str]:
    """读取 HTML 中所有 data-claim；同键同值可重复，异值即报错。"""
    if not isinstance(html_text, str):
        raise ClaimsError("HTML 必须是字符串")
    parser = _ClaimHTMLParser()
    try:
        parser.feed(html_text)
        parser.close()
    except ClaimsError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ClaimsError(f"HTML 解析失败：{type(exc).__name__}: {exc}") from exc
    out: dict[str, str] = {}
    for key, attr, visible in parser.spans:
        value = _claim_token_from_span(key, attr, visible)
        if key in out and out[key] != value:
            raise ClaimsError(
                f"data-claim={key!r} 重复且值不一致：{out[key]!r} vs {value!r}"
            )
        out[key] = value
    return out


def reconcile_html_claims(
    html_text: str,
    claims: Mapping[str, Any],
    required: Iterable[str] | None = None,
) -> list[str]:
    """把 HTML 的 data-claim 与 canonical claims 对账，返回问题列表。"""
    issues = claims_issues(claims)
    if issues:
        return [f"claims：{x}" for x in issues]
    try:
        actual = extract_html_claims(html_text)
    except ClaimsError as exc:
        return [str(exc)]
    need = tuple(HTML_REQUIRED_CLAIMS if required is None else required)
    for key in need:
        if key not in actual:
            issues.append(f"HTML 缺少 data-claim={key!r}")
    for key, got in actual.items():
        try:
            expected = _claim_text(claim_value(claims, key))
        except KeyError:
            issues.append(f"HTML 含未登记 data-claim={key!r}")
            continue
        if key.startswith("counts."):
            expected = _normalise_count_token(expected)
            got = _normalise_count_token(got)
        if expected != got:
            issues.append(
                f"HTML data-claim={key!r} 值 {got!r} != canonical {expected!r}"
            )
    return issues


def count_csv_rows(csv_text: str) -> int:
    """统计 CSV 数据行数（不含表头；UTF-8 BOM 与带换行的引号字段均可）。"""
    if not isinstance(csv_text, str):
        raise ClaimsError("CSV 必须是字符串")
    text = csv_text.lstrip("\ufeff")
    try:
        rows = csv.reader(io.StringIO(text, newline=""))
        try:
            next(rows)  # 表头
        except StopIteration:
            return 0
        n = 0
        for row in rows:
            if row and any(str(cell).strip() for cell in row):
                n += 1
        return n
    except csv.Error as exc:
        raise ClaimsError(f"CSV 解析失败：{exc}") from exc


def _csv_input_for(csv_texts: Mapping[str, Any], status: str) -> Any:
    labels = (status, CSV_COUNT_FILES[status], STATUS_LABELS[status], *STATUS_ALIASES[status])
    for key in labels:
        if key in csv_texts:
            return csv_texts[key]
    return None


def reconcile_csv_counts(
    claims: Mapping[str, Any], csv_texts: Mapping[str, str]
) -> list[str]:
    """用 selected/rejected/unjudged 三份 CSV 的数据行数核对 claims.counts。

    ``csv_texts`` 的键可为内部状态（selected 等）、文件名（selected.csv）或
    已批准的主标签。只数数据行，不比较单元格内容。
    """
    issues = claims_issues(claims)
    if issues:
        return [f"claims：{x}" for x in issues]
    if not isinstance(csv_texts, Mapping):
        return ["csv_texts 必须是 mapping"]
    counts = claims["counts"]
    actual: dict[str, int] = {}
    for status in STATUS_KEYS:
        text = _csv_input_for(csv_texts, status)
        if text is None:
            issues.append(f"缺少 {CSV_COUNT_FILES[status]}")
            continue
        if not isinstance(text, str):
            issues.append(f"{CSV_COUNT_FILES[status]} 必须是 CSV 字符串")
            continue
        try:
            n = count_csv_rows(text)
        except ClaimsError as exc:
            issues.append(f"{CSV_COUNT_FILES[status]}：{exc}")
            continue
        actual[status] = n
        if n != counts[status]:
            issues.append(
                f"{CSV_COUNT_FILES[status]} 数据行 {n} != counts.{status} {counts[status]}"
            )
    if len(actual) == len(STATUS_KEYS):
        computed_total = sum(actual.values())
        if computed_total != counts["total"]:
            issues.append(
                f"三份 CSV 数据行合计 {computed_total} != counts.total {counts['total']}"
            )
        if "judged" in counts:
            computed_judged = actual["selected"] + actual["rejected"]
            if computed_judged != counts["judged"]:
                issues.append(
                    f"CSV 入选+否决 {computed_judged} != counts.judged {counts['judged']}"
                )
    return issues


def render_markdown_summary(claims: Mapping[str, Any]) -> str:
    """生成唯一可解析的 Markdown 计数摘要；不使用“未判定”状态词。"""
    validate_claims(claims)
    counts = claims["counts"]
    tags = claims["tags"]
    return (
        f"- 本次 {counts['total']} 只：判定 {counts['judged']}"
        f"（{tags['selected']} {counts['selected']} / {tags['rejected']} {counts['rejected']}）"
        f"、{tags['unjudged']} {counts['unjudged']}。"
    )


def parse_markdown_counts(markdown: str) -> dict[str, int]:
    """从 Markdown 的“本次 N 只……”摘要行解析计数。

    兼容“（其中规模未核实 0）”旧尾注，但不会把“未判定”当作 unjudged 标签。
    找不到或出现多个互相冲突的摘要时抛 ClaimsError。
    """
    if not isinstance(markdown, str):
        raise ClaimsError("Markdown 必须是字符串")
    found: list[dict[str, int]] = []
    for match in _MD_COUNTS_RE.finditer(markdown):
        def _int(name: str) -> int:
            return int(match.group(name).replace(",", ""))

        selected = _int("selected")
        rejected = _int("rejected")
        judged = _int("judged") if match.group("judged") else selected + rejected
        found.append(
            {
                "total": _int("total"),
                "judged": judged,
                "selected": selected,
                "rejected": rejected,
                "unjudged": _int("unjudged"),
            }
        )
    if not found:
        raise ClaimsError(
            "Markdown 未找到合法的计数摘要（要求：本次 N 只：判定 N（入选/可投候选 X / 否决 Y）、资料不全 Z）"
        )
    first = found[0]
    for other in found[1:]:
        if other != first:
            raise ClaimsError("Markdown 出现多个互相冲突的计数摘要")
    return first


def reconcile_markdown_counts(markdown: str, claims: Mapping[str, Any]) -> list[str]:
    """把 Markdown 摘要行解析结果与 canonical claims.counts 对账。"""
    issues = claims_issues(claims)
    if issues:
        return [f"claims：{x}" for x in issues]
    try:
        actual = parse_markdown_counts(markdown)
    except ClaimsError as exc:
        return [str(exc)]
    counts = claims["counts"]
    for key in ("total", "judged", "selected", "rejected", "unjudged"):
        expected = counts.get(key)
        if expected is None and key == "judged":
            expected = counts["selected"] + counts["rejected"]
        if expected is not None and actual[key] != expected:
            issues.append(
                f"Markdown {key}={actual[key]} != canonical counts.{key}={expected}"
            )
    return issues


def reconcile_surfaces(
    claims: Mapping[str, Any],
    *,
    html_text: str | None = None,
    markdown: str | None = None,
    csv_texts: Mapping[str, str] | None = None,
) -> list[str]:
    """一次核对已提供的 HTML/Markdown/CSV 展示面；未提供的面跳过。"""
    issues = claims_issues(claims)
    if issues:
        return [f"claims：{x}" for x in issues]
    if html_text is not None:
        issues.extend(reconcile_html_claims(html_text, claims))
    if markdown is not None:
        issues.extend(reconcile_markdown_counts(markdown, claims))
    if csv_texts is not None:
        issues.extend(reconcile_csv_counts(claims, csv_texts))
    return issues


def require_consistent(issues: Iterable[str]) -> None:
    """供闸门使用的便捷封装：非空 issues 抛 ClaimsConsistencyError。"""
    materialized = [str(x) for x in issues if str(x)]
    if materialized:
        raise ClaimsConsistencyError(materialized)
