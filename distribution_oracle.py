#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v464 功能一（指数估值分布）全历史独立 oracle。

只依赖标准库；若环境有 numpy，则自动启用等价的向量化快路径（未安装时回退
纯 Python 参考路径，结果应逐位一致）。**不导入、不调用** ``distribution.py``
或 ``stats.percentile`` 的生产计算函数，也不读取任何生产缓存/报告；一切只从
冻结输入 ``distribution_oracle_inputs`` 重算。

冻结输入（schema = ``iia-distribution-oracle-inputs/1``）::

    {
      "schema": ".../1",
      "params": {
        "window": 100,
        "gate": {"rule": "seen_le_low_and_gt_high",
                 "low": 0.20, "high": 0.80, "warmup": 100},
        "zone_bins_pct": [20.0, 35.0, 65.0, 80.0],
        "zones": ["低估", "次低", "中", "次高", "高估"],
        "median": {"order": "nonnegative_first_negative_last",
                   "even": "lower_middle"},
        "market_scope": "global_merged_all_areas",
        "date_axis_policy": "single_common_axis_cn_primary",
        "tail_policy": "keep_all_actual_dates",
        "final_alignment": "none",
        "axis_source": "000001",
        "equal_weight": true
      },
      "axis_source": "000001",          # 或 cn_union / all_union
      "date_axis": ["1991-07-15", ...], # 交易日轴（正常为 000001 的日期）
      "indices": [
        {"area": "cn", "code": "000001", "name": "上证指数",
         "dates": ["1991-07-15", ...],  # 该指数自己的交易日（逐日原始行）
         "values": {"PE": [float | null, ...],  # 与 dates 等长、分位前原始值
                    "PB": [...], "PS": [...]}}
      ],
      "universe": {"total": 557, "loaded": 557,
                   "codes": [{"area": "cn", "code": "000001", "name": "..."}],
                   "failures": [...]},
      "production": {...}               # 可选：final_end / end_by_metric 等摘要
    }

``null`` 表示该交易日观测缺失；零值也按缺失规范化为 ``null``（不得用 0 或前值填充）。
``dates`` 按升序排列。
日期必须是 ``YYYY-MM-DD``；缺失日仍在日期轴占位，但不计为有效观测
（估值暖机按累计有效观测计，不按日期位置计）。

重算口径（与功能一一致，独立实现）：

* PC估值排序：非负值在前、负值在后；同号内升序，``5 < 10 < -20 < -5``；
  PE/PB/PS 倍数 0 视为无效（无定义、无法计算）、按缺失处理、不排最低；
  负值保留并视为更高估值；净利润为 0 是有效财务事实，财务原值 0/负不删改；
* 扩张分位：累计 100 个有效观测（非缺失、非零）才出第一个分位；不足 100 时
  即使行数/交易日位置已过 100 也输出 None；缺失日输出 None、不占有效观测、
  不按日历补空行、不填充；
  并列取平均秩，``pct = (avg_rank - 1) / (n - 1)``；
* 门控：保留满 warmup 行保护；历史分位曾 ``<= 0.20`` 且曾 ``> 0.80``（先后不限），
  满足当天起生效；估值分位在累计 100 个有效观测前为 None，门控不额外延迟首个分位；
  缺失日 pct 为 None，当天不计入；门控不重置；
* 分区：``x = pct * 100``；``x <= 20`` 低区，``<= 35`` 次低区，``<= 65`` 中区，
  ``<= 80`` 次高区，其余高区（端点归左档）；
* 每日样本：只有当日分位非 None 且门控通过的指数计入；PE/PB/PS 独立分母；
* 中位数：样本按PC估值排序（非负在前、负值在后），偶数取中间偏低；
* 中位分位：只对默认图有效日期序列（不晚于该指标最新统计日、A/H真实开市且
双方有效计入>0）的每日中位数序列做扩张分位（累计 100 个有效中位观测暖机、缺失不填充）；
* 全市场合并：A/港/美所有指数进入同一池，共用 ``date_axis``；每只指数一票，
  PE/PB/PS 各自独立分母；不是分市场三套；
* 新日期轴 ``valid_vote_union``：对本次成功数据集独立重算分位与进入分区门，
  取“当日有有效计票（有效分位且已取得进入分区资格）”的交易日并集（升序去重）；
  各指标当日分母>0 才出行，不补自然日、不前填、不跨市场补票；
* 全市场估值分布最新统计日：A/H 当日真实开市且对 PE/PB/PS 都至少有一个有效计入
  样本的最近共同交易日；US 仅 1 只，不作决定门槛。三指标无同一可用日时按指标分别取
  各自最新可用日；该日之后的行保留为统计日之后原始记录，不删除、不进入默认图；
* 统计日之后原始记录如实保留：有非零分母的实际交易日全部保留，不做任何分母阈值裁剪，
  也不做三指标最小末日对齐；每个指标保留自己的实际末端，顶层 ``date`` 为
  各指标末日的较晚者，``end_by_metric`` 逐项记录真实末日。

注意：``trim_incomplete_tail`` 仅为停用后的兼容空操作；正式重算从不调用它。
"""
from __future__ import annotations

import bisect
import copy
import datetime as dt
import gzip
import json
import math
import os
import pathlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

try:  # 可选加速；没有 numpy 时全部走纯 Python 分支
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

SCHEMA = "iia-distribution-oracle-inputs/1"
RESULT_SCHEMA = "iia-distribution-oracle-result/1"
VERIFY_SCHEMA = "iia-distribution-oracle-verify/1"
INPUTS_FILENAME = "distribution_oracle_inputs.json.gz"

METRICS: tuple[str, ...] = ("PE", "PB", "PS")
WINDOW = 100
GATE_LOW = 0.20
GATE_HIGH = 0.80
ZONE_BINS_PCT: tuple[float, ...] = (20.0, 35.0, 65.0, 80.0)
ZONE_NAMES: tuple[str, ...] = ("低估", "次低", "中", "次高", "高估")
AXIS_SOURCES: tuple[str, ...] = ("000001", "cn_union", "all_union",
                                 "valid_vote_union")
AXIS_SOURCE_VALID_VOTES = "valid_vote_union"
LEGACY_AXIS_SOURCES: tuple[str, ...] = ("000001", "cn_union", "all_union")
MARKET_SCOPE = "global_merged_all_areas"
DATE_AXIS_POLICY = "valid_vote_union_all_areas"
LEGACY_DATE_AXIS_POLICY = "single_common_axis_cn_primary"
TAIL_POLICY = "keep_all_actual_dates"
METRIC_TAIL_POLICY = "none"

__all__ = [
    "SCHEMA",
    "RESULT_SCHEMA",
    "VERIFY_SCHEMA",
    "INPUTS_FILENAME",
    "METRICS",
    "WINDOW",
    "GATE_LOW",
    "GATE_HIGH",
    "ZONE_BINS_PCT",
    "ZONE_NAMES",
    "AXIS_SOURCES",
    "AXIS_SOURCE_VALID_VOTES",
    "LEGACY_AXIS_SOURCES",
    "MARKET_SCOPE",
    "DATE_AXIS_POLICY",
    "LEGACY_DATE_AXIS_POLICY",
    "TAIL_POLICY",
    "METRIC_TAIL_POLICY",
    "OracleInputError",
    "default_params",
    "build_inputs",
    "write_inputs",
    "load_inputs",
    "validate_inputs",
    "expanding_percentiles_missing",
    "zone_gate_mask",
    "zone_index",
    "valuation_median",
    "trim_incomplete_tail",
    "recompute",
    "recompute_history",
    "verify_distribution",
]


class OracleInputError(ValueError):
    """冻结输入不合法（结构/类型/口径参数/交易日轴）。"""


# ------------------------------------------------------------------ 参数

def _axis_policy_for(axis_source: str) -> str:
    """日期轴口径随 axis_source 固定；旧 source 仅用于复核历史冻结输入。"""
    return (DATE_AXIS_POLICY if axis_source == AXIS_SOURCE_VALID_VOTES
            else LEGACY_DATE_AXIS_POLICY)


def default_params(axis_source: str = "000001") -> dict[str, Any]:
    """返回功能一冻结输入的规范 params（可 JSON 序列化）。"""
    if axis_source not in AXIS_SOURCES:
        raise OracleInputError(f"未知 axis_source：{axis_source!r}")
    return {
        "window": WINDOW,
        "gate": {
            "rule": "seen_le_low_and_gt_high",
            "low": GATE_LOW,
            "high": GATE_HIGH,
            "warmup": WINDOW,
        },
        "zone_bins_pct": [float(x) for x in ZONE_BINS_PCT],
        "zones": list(ZONE_NAMES),
        "median": {
            "order": "nonnegative_first_negative_last",
            "even": "lower_middle",
        },
        "market_scope": MARKET_SCOPE,
        "date_axis_policy": _axis_policy_for(axis_source),
        "tail_policy": TAIL_POLICY,
        "final_alignment": METRIC_TAIL_POLICY,
        "axis_source": axis_source,
        "equal_weight": True,
    }


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_num(mapping: Mapping[str, Any], key: str, expected: float,
               where: str) -> None:
    value = mapping.get(key)
    if not _is_num(value) or float(value) != float(expected):
        raise OracleInputError(
            f"{where}.{key} 必须为 {expected!r}（功能一口径固定），得到 {value!r}")


def _validate_params(params: Any, axis_source: str | None = None) -> Mapping[str, Any]:
    if not isinstance(params, Mapping):
        raise OracleInputError("params 必须是 mapping")
    window = params.get("window")
    if isinstance(window, bool) or not isinstance(window, int) or window != WINDOW:
        raise OracleInputError(f"params.window 必须为 {WINDOW}，得到 {window!r}")

    gate = params.get("gate")
    if not isinstance(gate, Mapping):
        raise OracleInputError("params.gate 必须是 mapping")
    if gate.get("rule") != "seen_le_low_and_gt_high":
        raise OracleInputError("params.gate.rule 必须为 seen_le_low_and_gt_high")
    _check_num(gate, "low", GATE_LOW, "params.gate")
    _check_num(gate, "high", GATE_HIGH, "params.gate")
    warmup = gate.get("warmup")
    if isinstance(warmup, bool) or not isinstance(warmup, int) or warmup != WINDOW:
        raise OracleInputError(f"params.gate.warmup 必须为 {WINDOW}，得到 {warmup!r}")

    bins = params.get("zone_bins_pct")
    if (not isinstance(bins, (list, tuple)) or len(bins) != len(ZONE_BINS_PCT)
            or any(not _is_num(x) or float(x) != expected
                   for x, expected in zip(bins, ZONE_BINS_PCT))):
        raise OracleInputError(
            f"params.zone_bins_pct 必须为 {list(ZONE_BINS_PCT)}，得到 {bins!r}")
    zones = params.get("zones")
    if not isinstance(zones, (list, tuple)) or list(zones) != list(ZONE_NAMES):
        raise OracleInputError(f"params.zones 必须为 {list(ZONE_NAMES)}")

    median = params.get("median")
    if not isinstance(median, Mapping):
        raise OracleInputError("params.median 必须是 mapping")
    if median.get("order") != "nonnegative_first_negative_last":
        raise OracleInputError("params.median.order 必须为 nonnegative_first_negative_last")
    if median.get("even") != "lower_middle":
        raise OracleInputError("params.median.even 必须为 lower_middle")

    if "trim" in params:
        raise OracleInputError(
            "旧 params.trim 分位裁剪已停用；当前口径 tail_policy=keep_all_actual_dates")
    if params.get("tail_policy") != TAIL_POLICY:
        raise OracleInputError(f"params.tail_policy 必须为 {TAIL_POLICY}")
    if params.get("final_alignment") != METRIC_TAIL_POLICY:
        raise OracleInputError(f"params.final_alignment 必须为 {METRIC_TAIL_POLICY}")
    if params.get("market_scope") != MARKET_SCOPE:
        raise OracleInputError(f"params.market_scope 必须为 {MARKET_SCOPE}")
    if params.get("equal_weight") is not True:
        raise OracleInputError("params.equal_weight 必须为 true")
    src = params.get("axis_source")
    if src not in AXIS_SOURCES:
        raise OracleInputError(f"params.axis_source 非法：{src!r}")
    want_policy = _axis_policy_for(src)
    if params.get("date_axis_policy") != want_policy:
        raise OracleInputError(
            f"params.date_axis_policy 必须为 {want_policy}（axis_source={src}）")
    if axis_source is not None and src != axis_source:
        raise OracleInputError(
            f"params.axis_source={src!r} 与顶层 axis_source={axis_source!r} 不一致")
    return params


def _resolve_params(axis_source: str, overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    """默认写规范全量 params；允许调用方传 distribution.meta['params'] 旧式字段。

    任何与功能一固定口径冲突的值都拒绝，不会被静默改写。
    """
    cand = default_params(axis_source)
    if overrides is None:
        return cand
    if not isinstance(overrides, Mapping):
        raise OracleInputError("params 必须是 mapping 或 None")

    if "window" in overrides:
        cand["window"] = overrides["window"]
    if "bins" in overrides:
        bins = overrides["bins"]
        try:
            values = [float(x) for x in bins]
        except (TypeError, ValueError) as exc:
            raise OracleInputError("params.bins 非法") from exc
        if values != [0.0, 20.0, 35.0, 65.0, 80.0, 100.0]:
            raise OracleInputError(f"params.bins 必须为 [0,20,35,65,80,100]，得到 {bins!r}")
    gate = overrides.get("gate")
    if gate is not None:
        if not isinstance(gate, Mapping):
            raise OracleInputError("params.gate 必须是 mapping")
        for key in ("rule", "low", "high", "warmup"):
            if key in gate:
                cand["gate"][key] = gate[key]
    for src_key, dst_key in (("gate_low", "low"), ("gate_high", "high"),
                             ("gate_warmup", "warmup")):
        if src_key in overrides:
            cand["gate"][dst_key] = overrides[src_key]
    if "zone_bins_pct" in overrides:
        cand["zone_bins_pct"] = list(overrides["zone_bins_pct"])
    if "zones" in overrides:
        cand["zones"] = list(overrides["zones"])
    median = overrides.get("median")
    if median is not None:
        if not isinstance(median, Mapping):
            raise OracleInputError("params.median 必须是 mapping")
        for key in ("order", "even"):
            if key in median:
                cand["median"][key] = median[key]
    if any(k in overrides for k in ("trim", "trim_lookback", "trim_threshold")):
        raise OracleInputError(
            "旧分位裁剪参数已停用；当前口径 tail_policy=keep_all_actual_dates")
    for key in ("tail_policy", "final_alignment", "market_scope", "date_axis_policy"):
        if key in overrides:
            cand[key] = overrides[key]
    if "equal_weight" in overrides:
        cand["equal_weight"] = overrides["equal_weight"]
    if "axis_source" in overrides and overrides["axis_source"] != axis_source:
        raise OracleInputError("params.axis_source 与 build_inputs 的 axis_source 不一致")
    _validate_params(cand, axis_source)
    return cand


# ------------------------------------------------------------------ 基础日期/索引

def _iso_date(value: Any) -> str:
    """把 date/datetime/ISO 字符串规整为 ``YYYY-MM-DD``（用于 build_inputs）。"""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value)
    head = text[:10]
    try:
        dt.date.fromisoformat(head)
    except ValueError as exc:
        raise OracleInputError(f"非法日期：{value!r}") from exc
    return head


def _is_iso_date_str(value: Any) -> bool:
    if (not isinstance(value, str) or len(value) != 10
            or value[4] != "-" or value[7] != "-"):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _validate_date_list(dates: Any, where: str) -> None:
    if not isinstance(dates, (list, tuple)) or not dates:
        raise OracleInputError(f"{where} 必须是非空日期列表")
    prev: str | None = None
    for j, d in enumerate(dates):
        if not _is_iso_date_str(d):
            raise OracleInputError(f"{where}[{j}] 不是 YYYY-MM-DD：{d!r}")
        if prev is not None and d <= prev:
            raise OracleInputError(f"{where} 必须严格递增且不重复：{prev!r} -> {d!r}")
        prev = d


def _date_int(iso: str) -> int:
    return int(iso[0:4] + iso[5:7] + iso[8:10])


def _entry_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _serialize_index_entry(entry: Any) -> dict[str, Any]:
    """接受 distribution 的 (info, dates, pcts, masks, values[, history]) 或 dict。"""
    if isinstance(entry, Mapping):
        info = entry
        dates = entry.get("dates")
        values = entry.get("values")
    else:
        if not isinstance(entry, Sequence) or isinstance(entry, (str, bytes)):
            raise OracleInputError("datasets 每项必须是 (info, dates, pcts, masks, values[, history]) 或 mapping")
        if len(entry) == 5:
            info, dates, _pcts, _masks, values = entry
        elif len(entry) == 6:
            # distribution.main 的 (info, dates, pcts, masks, values, history_info)
            info, dates, _pcts, _masks, values, _history = entry
        elif len(entry) == 3:
            info, dates, values = entry
        elif len(entry) == 2:
            info, dates = entry
            values = info.get("values") if isinstance(info, Mapping) else None
        else:
            raise OracleInputError("datasets 元组项长度须为 2/3/5/6（info, dates, ..., values[ , history]）")
    if values is None or not isinstance(values, Mapping):
        raise OracleInputError("dataset 缺少 values（PE/PB/PS 原始观测 mapping）")
    area = _entry_attr(info, "area")
    code = _entry_attr(info, "code")
    name = _entry_attr(info, "name", "") or ""
    if not isinstance(area, str) or not area or not isinstance(code, str) or not code:
        raise OracleInputError(f"dataset 缺少合法 area/code：{area!r}/{code!r}")
    if not isinstance(dates, Sequence) or isinstance(dates, (str, bytes)):
        raise OracleInputError(f"{area}:{code} dates 必须是序列")
    iso_dates = [_iso_date(d) for d in dates]
    _validate_date_list(iso_dates, f"{area}:{code}.dates")
    out_values: dict[str, list[float | None]] = {}
    for label in METRICS:
        seq = values.get(label)
        if seq is None:
            seq = [None] * len(iso_dates)
        if not isinstance(seq, Sequence) or isinstance(seq, (str, bytes)):
            raise OracleInputError(f"{area}:{code}.values[{label}] 必须是序列")
        if len(seq) != len(iso_dates):
            raise OracleInputError(
                f"{area}:{code}.values[{label}] 长度 {len(seq)} != dates {len(iso_dates)}")
        converted: list[float | None] = []
        for k, value in enumerate(seq):
            if value is None:
                converted.append(None)
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise OracleInputError(
                    f"{area}:{code}.values[{label}][{k}] 必须是数字或 null，得到 {value!r}")
            num = float(value)
            if not math.isfinite(num):
                raise OracleInputError(
                    f"{area}:{code}.values[{label}][{k}] 不是有限数：{value!r}")
            # 零值按估值口径视为缺失；冻结时统一为 null，避免下游把 0 当有效低估值。
            converted.append(None if num == 0.0 else num)
        out_values[label] = converted
    return {"area": area, "code": code, "name": str(name), "dates": iso_dates,
            "values": out_values}


def _derive_axis(entries: Sequence[Mapping[str, Any]], axis_source: str) -> list[str]:
    if axis_source == "valid_vote_union":
        # 独立从原始值重算分位与进入分区门，取实际有有效计票的交易日并集。
        # 不读生产 counts；不使用 000001/A股优先回退链；不补自然日/不前填。
        merged: set[str] = set()
        for e in entries:
            for metric in METRICS:
                vals = e["values"][metric]
                pcts = expanding_percentiles_missing(vals)
                gate = zone_gate_mask(pcts)
                for d, pv, ok in zip(e["dates"], pcts, gate):
                    if pv is not None and ok:
                        merged.add(d)
        if not merged:
            raise OracleInputError("axis_source=valid_vote_union 没有任何有效计票交易日")
        return sorted(merged)
    if axis_source == "000001":
        primary = [e for e in entries if e.get("area") == "cn" and e.get("code") == "000001"]
        if len(primary) != 1:
            raise OracleInputError(
                f"axis_source=000001 需要恰好一个 cn:000001 数据集，实际 {len(primary)} 个")
        return list(primary[0]["dates"])
    if axis_source == "cn_union":
        pool = [e for e in entries if e.get("area") == "cn"]
        if not pool:
            raise OracleInputError("axis_source=cn_union 没有 A 股数据集")
    elif axis_source == "all_union":
        pool = list(entries)
        if not pool:
            raise OracleInputError("axis_source=all_union 没有数据集")
    else:
        raise OracleInputError(f"未知 axis_source：{axis_source!r}")
    merged: set[str] = set()
    for e in pool:
        merged.update(e["dates"])
    return sorted(merged)


def _universe_of(sources: Iterable[Any] | None, entries: Sequence[Mapping[str, Any]],
                 failures: Iterable[Any] | None) -> dict[str, Any]:
    codes: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for info in (sources or []):
        area = _entry_attr(info, "area")
        code = _entry_attr(info, "code")
        name = _entry_attr(info, "name", "") or ""
        if not isinstance(area, str) or not isinstance(code, str):
            continue
        key = (area, code)
        if key in seen:
            continue
        seen.add(key)
        codes.append({"area": area, "code": code, "name": str(name)})
    if not codes:
        for e in entries:
            if (e["area"], e["code"]) not in seen:
                seen.add((e["area"], e["code"]))
                codes.append({"area": e["area"], "code": e["code"], "name": e["name"]})
    fails: list[Any] = []
    for f in (failures or []):
        if isinstance(f, Mapping):
            fails.append(dict(f))
        else:
            fails.append(f)
    return {"total": len(codes), "loaded": len(entries),
            "codes": codes, "failures": fails}


# ------------------------------------------------------------------ 冻结输入 build/write/load

def build_inputs(datasets: Iterable[Any], *, axis_source: str = "000001",
                 date_axis: Iterable[Any] | None = None,
                 params: Mapping[str, Any] | None = None,
                 universe: Iterable[Any] | None = None,
                 failures: Iterable[Any] | None = None,
                 final_end: Any = None,
                 end_by_metric: Mapping[str, Any] | None = None,
                 meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """从 distribution 生产内存里的原始序列构造冻结输入（不碰 history_manifest）。

    ``datasets`` 直接接收 ``distribution.main`` 的
    ``[(info, dates, pcts, masks, values), ...]``；只读取 info 的
    area/code/name、dates 与 values（PE/PB/PS 原始值，缺失为 None），
    忽略 pcts/masks（分位/门控由 oracle 独立重算）。也接受 mapping 项。

    ``date_axis`` 可传 distribution.main 里的 date_axis 集合；若提供会校验它与
    ``axis_source`` 应有的日期轴完全一致。``universe`` 传全部 items（失败项也在内），
    ``failures`` 传失败列表。``final_end`` / ``end_by_metric`` 是生产保留各指标
    实际末端后的摘要（可选）；oracle 会独立重算并与之一致性核对。旧
    ``partial_dates`` 裁剪摘要已删除，不再接受。
    """
    if axis_source not in AXIS_SOURCES:
        raise OracleInputError(f"未知 axis_source：{axis_source!r}")
    resolved = _resolve_params(axis_source, params)
    entries = [_serialize_index_entry(x) for x in datasets]
    if not entries:
        raise OracleInputError("datasets 不能为空")
    seen: set[tuple[str, str]] = set()
    for e in entries:
        key = (e["area"], e["code"])
        if key in seen:
            raise OracleInputError(f"重复指数：{key[0]}:{key[1]}")
        seen.add(key)
    derived_axis = _derive_axis(entries, axis_source)
    if date_axis is not None:
        given = sorted({_iso_date(x) for x in date_axis})
        if given != derived_axis:
            raise OracleInputError(
                "date_axis 与 axis_source 推导的日期轴不一致"
                f"（given={len(given)} derived={len(derived_axis)}）")
    universe_obj = _universe_of(universe, entries, failures)
    result: dict[str, Any] = {
        "schema": SCHEMA,
        "feature": "功能一",
        "frozen_meaning": (
            "raw pre-percentile PE/PB/PS observations; null=missing (zero normalized "
            "to missing); dates are each index's loaded trading-day rows; one global "
            "merged pool of all areas on a single common date axis"),
        "params": resolved,
        "axis_source": axis_source,
        "date_axis": derived_axis,
        "indices": entries,
        "universe": universe_obj,
    }
    production: dict[str, Any] = {}
    if final_end is not None:
        production["final_end"] = _iso_date(final_end)
    if end_by_metric is not None:
        if not isinstance(end_by_metric, Mapping):
            raise OracleInputError("end_by_metric 必须是 mapping")
        production["end_by_metric"] = {
            str(k): ("" if v in (None, "") else _iso_date(v))
            for k, v in end_by_metric.items()
        }
    if meta is not None:
        # meta 只作旁证保存，不参与重算；确保可 JSON 序列化。
        production["meta"] = json.loads(json.dumps(meta, ensure_ascii=False, default=str))
    if production:
        result["production"] = production
    return result


def write_inputs(path: Any, inputs: Mapping[str, Any], *, compresslevel: int = 6) -> pathlib.Path:
    """原子写冻结输入；文件名以 ``.gz`` 结尾时 gzip 压缩，否则写纯 JSON。"""
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        if target.name.endswith(".gz"):
            with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=compresslevel) as fh:
                json.dump(inputs, fh, ensure_ascii=False, separators=(",", ":"))
        else:
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(inputs, fh, ensure_ascii=False, separators=(",", ":"))
        tmp.replace(target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return target


def _read_json_maybe_gz(path: Any) -> Any:
    raw = pathlib.Path(path).read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def load_inputs(path: Any) -> dict[str, Any]:
    """读回 ``write_inputs`` 写出的冻结输入（自动识别 gzip）。"""
    obj = _read_json_maybe_gz(path)
    if not isinstance(obj, dict):
        raise OracleInputError("冻结输入不是 JSON object")
    return obj


# ------------------------------------------------------------------ 输入校验

def validate_inputs(inputs: Any) -> dict[str, Any]:
    """校验冻结输入，返回覆盖统计；不合法抛 OracleInputError。"""
    if not isinstance(inputs, Mapping):
        raise OracleInputError("冻结输入必须是 mapping")
    if inputs.get("schema") != SCHEMA:
        raise OracleInputError(
            f"schema 必须为 {SCHEMA!r}，得到 {inputs.get('schema')!r}")
    axis_source = inputs.get("axis_source")
    if axis_source not in AXIS_SOURCES:
        raise OracleInputError(f"axis_source 非法：{axis_source!r}")
    _validate_params(inputs.get("params"), axis_source)

    axis = inputs.get("date_axis")
    _validate_date_list(axis, "date_axis")
    entries = inputs.get("indices")
    if not isinstance(entries, (list, tuple)) or not entries:
        raise OracleInputError("indices 必须是非空列表")
    seen: set[tuple[str, str]] = set()
    n_points = n_valid = n_missing = 0
    for i, e in enumerate(entries):
        if not isinstance(e, Mapping):
            raise OracleInputError(f"indices[{i}] 必须是 mapping")
        area, code = e.get("area"), e.get("code")
        if not isinstance(area, str) or not area or not isinstance(code, str) or not code:
            raise OracleInputError(f"indices[{i}] area/code 非法")
        if (area, code) in seen:
            raise OracleInputError(f"indices 重复：{area}:{code}")
        seen.add((area, code))
        dates = e.get("dates")
        _validate_date_list(dates, f"indices[{i}]({area}:{code}).dates")
        values = e.get("values")
        if not isinstance(values, Mapping):
            raise OracleInputError(f"indices[{i}]({area}:{code}).values 必须是 mapping")
        n = len(dates)
        for metric in METRICS:
            seq = values.get(metric)
            if not isinstance(seq, (list, tuple)):
                raise OracleInputError(
                    f"indices[{i}]({area}:{code}).values[{metric}] 必须是序列")
            if len(seq) != n:
                raise OracleInputError(
                    f"indices[{i}]({area}:{code}).values[{metric}] 长度 {len(seq)} != dates {n}")
            for k, v in enumerate(seq):
                if v is None:
                    n_missing += 1
                    continue
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    raise OracleInputError(
                        f"indices[{i}]({area}:{code}).values[{metric}][{k}] 非数字：{v!r}")
                fv = float(v)
                if not math.isfinite(fv):
                    raise OracleInputError(
                        f"indices[{i}]({area}:{code}).values[{metric}][{k}] 非有限数：{v!r}")
                if fv == 0.0:
                    n_missing += 1
                    continue
                n_valid += 1
            n_points += n
    derived = _derive_axis(entries, axis_source)
    if list(axis) != derived:
        raise OracleInputError(
            "date_axis 与 axis_source 推导的日期轴不一致"
            f"（given={len(axis)} derived={len(derived)}）")

    universe = inputs.get("universe")
    if universe is not None:
        if not isinstance(universe, Mapping):
            raise OracleInputError("universe 必须是 mapping")
        if universe.get("loaded") != len(entries):
            raise OracleInputError(
                f"universe.loaded={universe.get('loaded')!r} != indices {len(entries)}")
        codes = universe.get("codes")
        if isinstance(codes, (list, tuple)) and codes:
            if universe.get("total") != len(codes):
                raise OracleInputError(
                    f"universe.total={universe.get('total')!r} != len(codes) {len(codes)}")
            code_set = set()
            for c in codes:
                if isinstance(c, Mapping):
                    code_set.add((c.get("area"), c.get("code")))
            missing = [f"{a}:{c}" for a, c in seen if (a, c) not in code_set]
            if missing:
                raise OracleInputError("universe.codes 缺少已加载指数：" + "、".join(missing[:5]))
    return {"indices": len(entries), "points": n_points,
            "valid_points": n_valid, "missing_points": n_missing}


# ------------------------------------------------------------------ 独立统计原语

def _pick_backend(backend: str) -> str:
    if backend not in ("auto", "numpy", "python"):
        raise ValueError(f"backend 必须为 auto/numpy/python，得到 {backend!r}")
    if backend == "numpy":
        if _np is None:
            raise RuntimeError("numpy 不可用，无法使用 backend='numpy'")
        return "numpy"
    if backend == "python":
        return "python"
    return "numpy" if _np is not None else "python"


def _as_float_array(values: Sequence[Any]):
    if _np is None:
        raise RuntimeError("numpy 不可用")
    return _np.fromiter(
        (_np.nan if v is None else float(v) for v in values),
        dtype=_np.float64, count=len(values))


_TRIU_CACHE: dict[int, Any] = {}


def _expanding_array(raw, window: int):
    """numpy 快路径：输入 float array（缺失为 NaN），返回同长 pct array（无分位为 NaN）。"""
    np = _np
    import audit_reference as _REF
    vals = [None if (np.isnan(x) or x == 0.0) else float(x) for x in raw]
    res = _REF.expanding_percentiles_missing(vals, warmup=window)
    return np.array([np.nan if v is None else v for v in res], dtype=np.float64)


def _gate_numpy(pct, warmup: int, low: float, high: float):
    np = _np
    valid = ~np.isnan(pct)
    seen_low = np.maximum.accumulate((pct <= low) & valid)
    seen_high = np.maximum.accumulate((pct > high) & valid)
    day = np.arange(pct.size)
    return valid & (day >= warmup - 1) & seen_low & seen_high


def _expanding_python(values: Sequence[Any], window: int) -> list[float | None]:
    """纯 Python 参考路径（PC估值排序 + 平均秩 + 累计 100 个有效观测暖机）。"""
    import audit_reference as _REF
    return _REF.expanding_percentiles_missing(values, warmup=window)


def expanding_percentiles_missing(values: Iterable[Any], *, window: int = WINDOW,
                                  backend: str = "auto") -> list[float | None]:
    """独立复算整条扩张分位序列（与生产 ``expanding_percentiles_missing`` 同口径）。

    None 与零值为缺失；缺失日输出 None、不进入排序、不占有效观测；暖机按该指标
    累计有效观测满 100 个计，不按行位置/日历补空行。
    负值保留并视为更高估值；非 None 非有限值/非法类型抛 ValueError。
    """
    clean: list[float | None] = []
    for i, v in enumerate(values):
        if v is None:
            clean.append(None)
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(f"values[{i}] 非数字：{v!r}")
        f = float(v)
        if not math.isfinite(f):
            raise ValueError(f"values[{i}] 不是有限数：{v!r}")
        clean.append(None if f == 0.0 else f)
    route = _pick_backend(backend)
    if route == "numpy":
        arr = _expanding_array(_as_float_array(clean), window)
        return [None if math.isnan(float(x)) else float(x) for x in arr]
    return _expanding_python(clean, window)


def zone_gate_mask(pcts: Sequence[float | None], *, warmup: int = WINDOW,
                   low: float = GATE_LOW, high: float = GATE_HIGH) -> list[bool]:
    """独立复算门控：满 warmup 后曾 <=low 且曾 >high，自满足当天起生效。"""
    out = [False] * len(pcts)
    seen_low = seen_high = False
    for i, p in enumerate(pcts):
        if p is None:
            continue
        if p <= low:
            seen_low = True
        if p > high:
            seen_high = True
        out[i] = (i >= warmup - 1) and seen_low and seen_high
    return out


def _zone_index_unchecked(pct: float) -> int:
    """功能一历史计数口径：x = pct*100，直接 <=20/35/65/80 判别（无 epsilon）。"""
    x = float(pct) * 100.0
    if x <= ZONE_BINS_PCT[0]:
        return 1
    if x <= ZONE_BINS_PCT[1]:
        return 2
    if x <= ZONE_BINS_PCT[2]:
        return 3
    if x <= ZONE_BINS_PCT[3]:
        return 4
    return 5


def zone_index(pct: float | None) -> int:
    """分位 -> 档位 1..5；端点归左档：0.20->1, 0.35->2, 0.65->3, 0.80->4。"""
    if pct is None:
        raise ValueError("分位为 None，不能分档")
    x = float(pct)
    if math.isnan(x) or not (0.0 <= x <= 1.0):
        raise ValueError(f"分位 {pct!r} 超出 [0,1] 值域")
    return _zone_index_unchecked(x)


def valuation_median(values: Iterable[Any]) -> float | None:
    """PC估值排序中位数：非负前、负值后；偶数取中间偏低；零值按缺失跳过。"""
    xs: list[float] = []
    for v in values:
        if v is None:
            continue
        f = float(v)
        if not math.isfinite(f):
            raise ValueError(f"中位数样本非有限：{v!r}")
        if f == 0.0:
            continue
        xs.append(f)
    if not xs:
        return None
    xs.sort(key=lambda x: (x < 0.0, x))
    return xs[(len(xs) - 1) // 2]


def trim_incomplete_tail(rows: Sequence[Mapping[str, Any]]
                         ) -> tuple[list[Mapping[str, Any]], list[str]]:
    """已停用：保留每个实际交易日，原样返回与空删除清单。

    历史 95% 分母阈值及 ``lookback/threshold`` 参数已移除，不再参与正式口径。
    """
    return list(rows), []


# ------------------------------------------------------------------ 重算

def _attach_median_pct(rows: list[dict[str, Any]], route: str, window: int,
                       selected: list[dict[str, Any]] | None = None) -> None:
    """只在 given/default 有效序列上复算中位历史分位；其余行置 None。"""
    for row in rows:
        row["median_pct"] = None
    targets = rows if selected is None else selected
    if not targets:
        return
    seq = [r.get("median") for r in targets]
    if route == "numpy":
        arr = _expanding_array(_as_float_array(seq), window)
        vals = [None if math.isnan(float(x)) else float(x) for x in arr]
    else:
        vals = _expanding_python(seq, window)
    for row, val in zip(targets, vals):
        row["median_pct"] = val


def _prepare_numpy_position(entries: Sequence[Mapping[str, Any]], axis: Sequence[str]):
    np = _np
    axis_int = np.fromiter((_date_int(d) for d in axis), dtype=np.int64, count=len(axis))
    prepared = []
    n_axis = len(axis_int)
    for ix in entries:
        di = np.fromiter((_date_int(d) for d in ix["dates"]), dtype=np.int64,
                         count=len(ix["dates"]))
        pos = np.searchsorted(axis_int, di)
        posc = np.minimum(pos, n_axis - 1)
        in_axis = (pos < n_axis) & (axis_int[posc] == di)
        prepared.append((pos, in_axis))
    return axis_int, prepared


def _compute_metric_numpy(entries: Sequence[Mapping[str, Any]], axis_dates: Sequence[str],
                          metric: str, params: Mapping[str, Any],
                          prepared) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    np = _np
    n_axis = len(axis_dates)
    n_idx = len(entries)
    dense = np.full((n_idx, n_axis), np.nan, dtype=np.float64)
    counts = np.zeros((5, n_axis), dtype=np.int32)
    area_names = sorted({str(ix["area"]) for ix in entries})
    area_positions = {a: k for k, a in enumerate(area_names)}
    area_present = np.zeros((len(area_names), n_axis), dtype=bool)
    area_counts = np.zeros((len(area_names), n_axis), dtype=np.int32)
    bins = np.asarray(ZONE_BINS_PCT, dtype=np.float64)
    window = int(params["window"])
    gate_cfg = params["gate"]
    low, high, warmup = float(gate_cfg["low"]), float(gate_cfg["high"]), int(gate_cfg["warmup"])
    for i, ix in enumerate(entries):
        pos, in_axis = prepared[i]
        raw = _as_float_array(ix["values"][metric])
        pct = _expanding_array(raw, window)
        gate = _gate_numpy(pct, warmup, low, high) & in_axis
        if not gate.any():
            continue
        ap = pos[gate]
        _ap_area = area_positions[str(ix["area"])]
        area_present[_ap_area, ap] = True
        area_counts[_ap_area, ap] += 1
        pct_g = pct[gate]
        zone = np.searchsorted(bins, pct_g * 100.0, side="left")
        flat = np.bincount(zone * n_axis + ap, minlength=5 * n_axis)
        counts += flat.reshape(5, n_axis).astype(np.int32, copy=False)
        dense[i, ap] = raw[gate]

    denom = counts.sum(axis=0, dtype=np.int64)
    active = denom > 0
    nn = (dense >= 0.0).sum(axis=0, dtype=np.int64)
    k = np.where(active, (denom - 1) // 2, 0)
    pos_sorted = np.sort(np.where(dense >= 0.0, dense, np.inf), axis=0)
    neg_sorted = np.sort(np.where(dense < 0.0, dense, np.inf), axis=0)
    from_pos = np.take_along_axis(pos_sorted, k[None, :], axis=0)[0]
    neg_k = np.clip(k - nn, 0, n_idx - 1)
    from_neg = np.take_along_axis(neg_sorted, neg_k[None, :], axis=0)[0]
    medians = np.where(k < nn, from_pos, from_neg)

    rows: list[dict[str, Any]] = []
    for j in np.flatnonzero(active):
        jj = int(j)
        rows.append({
            "date": axis_dates[jj],
            "denom": int(denom[jj]),
            "zones": [int(counts[z, jj]) for z in range(5)],
            "area_counts": {a: int(area_counts[k, jj]) for k, a in enumerate(area_names)},
            "areas": [a for k, a in enumerate(area_names) if area_counts[k, jj] > 0],
            "median": float(medians[jj]),
            "median_pct": None,
        })
    # 中位历史分位必须在确定默认图有效序列后统一附加（见 _recompute_validated）。
    summary = {
        "areas": area_names,
        "multi_area_days": int((area_present.sum(axis=0) >= 2).sum()),
        "area_days": {a: int(area_present[k].sum()) for k, a in enumerate(area_names)},
    }
    return rows, summary


def _compute_metric_python(entries: Sequence[Mapping[str, Any]], axis_dates: Sequence[str],
                           metric: str, params: Mapping[str, Any]
                           ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    n_axis = len(axis_dates)
    pos_map = {d: i for i, d in enumerate(axis_dates)}
    counts = [[0, 0, 0, 0, 0] for _ in range(n_axis)]
    samples: list[list[float]] = [[] for _ in range(n_axis)]
    area_names = sorted({str(ix["area"]) for ix in entries})
    area_present: list[set[str]] = [set() for _ in range(n_axis)]
    area_counts: list[dict[str, int]] = [{a: 0 for a in area_names} for _ in range(n_axis)]
    window = int(params["window"])
    gate_cfg = params["gate"]
    low, high, warmup = float(gate_cfg["low"]), float(gate_cfg["high"]), int(gate_cfg["warmup"])
    for ix in entries:
        vals = ix["values"][metric]
        pct = _expanding_python(vals, window)
        gate = zone_gate_mask(pct, warmup=warmup, low=low, high=high)
        for d, pv, ok, raw in zip(ix["dates"], pct, gate, vals):
            if pv is None or not ok:
                continue
            j = pos_map.get(d)
            if j is None:
                continue
            z = _zone_index_unchecked(pv)
            counts[j][z - 1] += 1
            samples[j].append(float(raw))
            area_present[j].add(str(ix["area"]))
            area_counts[j][str(ix["area"])] += 1
    rows: list[dict[str, Any]] = []
    for j in range(n_axis):
        arr = counts[j]
        denom = sum(arr)
        if denom <= 0:
            continue
        rows.append({
            "date": axis_dates[j],
            "denom": int(denom),
            "zones": list(arr),
            "area_counts": {a: int(area_counts[j][a]) for a in area_names},
            "areas": [a for a in area_names if area_counts[j][a] > 0],
            "median": valuation_median(samples[j]),
            "median_pct": None,
        })
    # 中位历史分位必须在确定默认图有效序列后统一附加（见 _recompute_validated）。
    summary = {
        "areas": area_names,
        "multi_area_days": sum(1 for areas in area_present if len(areas) >= 2),
        "area_days": {a: sum(1 for areas in area_present if a in areas) for a in area_names},
    }
    return rows, summary


def _latest_index_snapshot(entries: Sequence[Mapping[str, Any]],
                           end_by_metric: Mapping[str, str],
                           route: str, params: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    window = int(params["window"])
    gate_cfg = params["gate"]
    low, high, warmup = float(gate_cfg["low"]), float(gate_cfg["high"]), int(gate_cfg["warmup"])
    for ix in entries:
        dates = ix["dates"]
        rec: dict[str, Any] = {}
        for metric in METRICS:
            end_date = str(end_by_metric.get(metric) or "")
            if not end_date:
                continue
            try:
                j = dates.index(end_date)
            except ValueError:
                continue
            vals = ix["values"][metric]
            if route == "numpy":
                raw = _as_float_array(vals)
                pct = _expanding_array(raw, window)
                gate = _gate_numpy(pct, warmup, low, high)
                pv = float(pct[j])
                if not bool(gate[j]) or math.isnan(pv):
                    continue
                x = pv * 100.0
                zone = _zone_index_unchecked(pv)
            else:
                pct_list = _expanding_python(vals, window)
                gate_list = zone_gate_mask(pct_list, warmup=warmup, low=low, high=high)
                pv = pct_list[j]
                if pv is None or not gate_list[j]:
                    continue
                x = float(pv) * 100.0
                zone = zone_index(pv)
            rec[metric] = {"date": end_date, "pct": float(x), "zone": int(zone)}
        if rec:
            out[f"{ix['area']}:{ix['code']}"] = rec
    return out


def _stats_days_from_history(rows_by_metric: Mapping[str, Sequence[Mapping[str, Any]]]
                              ) -> dict[str, Any]:
    """由独立重算的逐日 A/港/美贡献复算全市场最新统计日（A/H 双市场 + 当日真实开市门槛）。"""
    try:
        import valuation_window as _vw_o
    except Exception:  # noqa: BLE001
        _vw_o = None
    _open_cache: dict[str, bool] = {}

    def _both_open(day: str) -> bool:
        if _vw_o is None:
            return False
        if day not in _open_cache:
            _open_cache[day] = (_vw_o.market_open("cn", day) is True
                                and _vw_o.market_open("hk", day) is True)
        return _open_cache[day]

    common: dict[str, list[str]] = {}
    for metric in METRICS:
        dates: list[str] = []
        for row in rows_by_metric.get(metric) or []:
            ac = row.get("area_counts") or {}
            if (int(ac.get("cn") or 0) > 0 and int(ac.get("hk") or 0) > 0
                    and _both_open(str(row.get("date") or ""))):
                dates.append(str(row.get("date") or ""))
        common[metric] = dates
    inter = set(common.get("PE") or []) & set(common.get("PB") or []) & set(common.get("PS") or [])
    unified = max(inter) if inter else None
    if unified:
        by_metric = {m: unified for m in METRICS}
        status = "unified"
    else:
        by_metric = {m: (max(common[m]) if common.get(m) else None) for m in METRICS}
        have = [v for v in by_metric.values() if v]
        status = "per_metric" if len(have) == len(METRICS) else ("partial" if have else "none")
    return {"latest_stats_day": unified, "stats_day_by_metric": by_metric,
            "stats_day_status": status}


def _recompute_validated(inputs: Mapping[str, Any], route: str, include_latest: bool,
                         stats: Mapping[str, Any]) -> dict[str, Any]:
    params = inputs["params"]
    axis = list(inputs["date_axis"])
    entries = inputs["indices"]
    rows_by_metric: dict[str, list[dict[str, Any]]] = {}
    area_by_metric: dict[str, dict[str, Any]] = {}
    if route == "numpy":
        _, prepared = _prepare_numpy_position(entries, axis)
        for metric in METRICS:
            rows, summary = _compute_metric_numpy(entries, axis, metric, params, prepared)
            rows_by_metric[metric] = rows
            area_by_metric[metric] = summary
    else:
        for metric in METRICS:
            rows, summary = _compute_metric_python(entries, axis, metric, params)
            rows_by_metric[metric] = rows
            area_by_metric[metric] = summary

    end_by_metric = {
        metric: (rows_by_metric[metric][-1]["date"] if rows_by_metric[metric] else "")
        for metric in METRICS
    }
    # 不删除任何指标的实际末端；顶层 date 取各指标真实末日的较晚者。
    final_end = max((d for d in end_by_metric.values() if d), default="")
    areas = sorted({str(e["area"]) for e in entries})
    try:
        import valuation_window as _vw_bench
        _obs: dict[str, Any] = {}
        for _e in entries:
            if (_e.get("area"), _e.get("code")) == ("cn", "000001"):
                _obs[_e["area"]] = {"code": _e.get("code"), "name": _e.get("name"),
                                     "dates": list(_e.get("dates") or [])}
        _vw_bench.register_benchmark_open(_obs)
    except Exception:  # noqa: BLE001
        pass
    stats_days = _stats_days_from_history(rows_by_metric)
    # 中位历史分位：仅在该指标默认图有效序列（<=最新统计日、A/H真实开市且
    # 双方有效计入>0）上做扩张分位；被排除日期的 median_pct 一律为 None。
    try:
        import valuation_window as _vw_med
        _window = int(params.get("window") or WINDOW)
        _open_cache: dict[str, bool] = {}

        def _both_open_day(_day: str) -> bool:
            if _day not in _open_cache:
                _open_cache[_day] = (_vw_med.market_open("cn", _day) is True
                                     and _vw_med.market_open("hk", _day) is True)
            return _open_cache[_day]

        for _metric in METRICS:
            _sd = (stats_days.get("stats_day_by_metric") or {}).get(_metric)
            _selected: list[dict[str, Any]] = []
            if _sd:
                for _r in rows_by_metric.get(_metric) or []:
                    _ac = _r.get("area_counts") or {}
                    if (str(_r.get("date") or "") > _sd
                            or int(_ac.get("cn") or 0) <= 0
                            or int(_ac.get("hk") or 0) <= 0):
                        continue
                    if not _both_open_day(_r["date"]):
                        continue
                    _selected.append(_r)
            _attach_median_pct(rows_by_metric[_metric], route, _window, _selected)
    except Exception:  # noqa: BLE001
        # 无法判定开市时宁可全部置空，不回退到过滤前全量序列。
        for _rows in rows_by_metric.values():
            for _r in _rows:
                _r["median_pct"] = None

    history = {metric: rows_by_metric[metric] for metric in METRICS}
    coverage = {
        "indices": int(stats["indices"]),
        "metric_series": int(stats["indices"]) * len(METRICS),
        "input_points": int(stats["points"]),
        "valid_points": int(stats["valid_points"]),
        "missing_points": int(stats["missing_points"]),
        "axis_dates": len(axis),
        "axis_source": inputs["axis_source"],
        "market_scope": MARKET_SCOPE,
        "areas": areas,
        "multi_area_days": {m: area_by_metric[m]["multi_area_days"] for m in METRICS},
        "area_days": {m: area_by_metric[m]["area_days"] for m in METRICS},
        "rows_by_metric": {m: len(history[m]) for m in METRICS},
        "rows_total": sum(len(history[m]) for m in METRICS),
        "latest_stats_day": stats_days["latest_stats_day"],
        "stats_day_by_metric": stats_days["stats_day_by_metric"],
        "stats_day_status": stats_days["stats_day_status"],
        "backend": route,
    }
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "feature": "功能一",
        "date": final_end,
        "final_end": final_end,
        "end_by_metric": end_by_metric,
        "axis_source": inputs["axis_source"],
        "market_scope": MARKET_SCOPE,
        "history": history,
        "coverage": coverage,
        "latest_stats_day": stats_days["latest_stats_day"],
        "stats_day_by_metric": stats_days["stats_day_by_metric"],
        "stats_day_status": stats_days["stats_day_status"],
    }
    if include_latest:
        result["latest"] = _latest_index_snapshot(entries, end_by_metric, route, params)
    return result


def recompute(inputs: Any, *, backend: str = "auto", include_latest: bool = False) -> dict[str, Any]:
    """从冻结输入独立重算；返回 ``{date, end_by_metric, history, coverage, ...}``。

    ``history`` 与 ``history_manifest.json`` 的 ``history`` 同形；每项指标均保留
    自己全部实际交易日，不做分位裁剪或最小末日日对齐。``date`` 为各指标真实末日
    的较晚者，逐指标末日见 ``end_by_metric``。``backend`` = auto/numpy/python。
    """
    if isinstance(inputs, (str, pathlib.Path)):
        inputs = load_inputs(inputs)
    stats = validate_inputs(inputs)
    route = _pick_backend(backend)
    return _recompute_validated(inputs, route, include_latest, stats)


def recompute_history(inputs: Any, *, backend: str = "auto") -> dict[str, list[dict[str, Any]]]:
    """只返回与 ``history_manifest['history']`` 对齐的 ``{PE/PB/PS: rows}``。"""
    return recompute(inputs, backend=backend)["history"]


def derived_history_rows(inputs: Any, *, backend: str = "auto"
                         ) -> dict[str, list[dict[str, Any]]]:
    """独立重建 v502 派生 history_manifest 的规范行（核心值+可复算标记）。

    只用于核对派生内容哈希；不读取生产生成的 history_manifest。
    """
    if isinstance(inputs, (str, pathlib.Path)):
        inputs = load_inputs(inputs)
    stats = validate_inputs(inputs)
    route = _pick_backend(backend)
    result = _recompute_validated(inputs, route, False, stats)
    rows_by_metric = result["history"]
    stats_days = _stats_days_from_history(rows_by_metric)
    by_metric = stats_days.get("stats_day_by_metric") or {}
    try:
        import valuation_window as _vw
    except Exception:  # noqa: BLE001
        _vw = None
    out: dict[str, list[dict[str, Any]]] = {}
    for metric in METRICS:
        sd = by_metric.get(metric)
        rows: list[dict[str, Any]] = []
        for r in rows_by_metric.get(metric) or []:
            ac = r.get("area_counts") or {}
            cn = int(ac.get("cn") or 0)
            hk = int(ac.get("hk") or 0)
            us = int(ac.get("us") or 0)
            a_h = cn > 0 and hk > 0
            all_three = cn > 0 and hk > 0 and us > 0
            try:
                both_open = bool(_vw is not None
                                 and _vw.market_open("cn", str(r.get("date") or "")) is True
                                 and _vw.market_open("hk", str(r.get("date") or "")) is True)
            except Exception:  # noqa: BLE001
                both_open = False
            exp_main = bool(sd and str(r.get("date") or "") <= sd and a_h and both_open)
            exp_rel = (
                "main" if exp_main else
                "no_main_stats_day" if not sd else
                "after_stats_day" if str(r.get("date") or "") > sd else
                "before_stats_day_market_closed" if not both_open else
                "before_stats_day_missing_a_or_hk")
            exp_tail = bool((not sd) or str(r.get("date") or "") > sd)
            rows.append({
                "date": r.get("date"), "denom": r.get("denom"),
                "zones": r.get("zones"), "median": r.get("median"),
                "median_pct": r.get("median_pct"),
                "area_counts": ac, "areas": r.get("areas"),
                "all_three_markets": all_three,
                "partial_markets": not all_three,
                "a_h_two_markets": a_h,
                "both_markets_open": both_open,
                "in_main_stats": exp_main,
                "main_relation": exp_rel,
                "tail_stats": exp_tail,
            })
        out[metric] = rows
    return out


# ------------------------------------------------------------------ verify

def _error_result(message: str, *, schema: str = VERIFY_SCHEMA) -> dict[str, Any]:
    return {
        "schema": schema,
        "ok": False,
        "checks": [{"id": "inputs.valid", "ok": False, "error": message}],
        "coverage": {},
        "max_abs_diff": None,
        "max_abs_diff_by_field": {},
        "bad": [message],
        "bad_count": 1,
    }


def verify_distribution(inputs: Any, history_manifest: Any, number_manifest: Any = None, *,
                        backend: str = "auto", float_tol: float = 1e-9,
                        ratio_tol: float = 1e-6, max_bad: int = 50) -> dict[str, Any]:
    """独立重算并逐日逐指标核对 history_manifest（可选 number_manifest）。

    返回 ``{ok, schema, checks, coverage, max_abs_diff, max_abs_diff_by_field,
    bad, bad_count, tolerances, final_end, backend}``。

    * 逐日核对 PE/PB/PS 的日期序列、denom、五区 zones、median、median_pct；
    * 若给 number_manifest：核对 date、最新 denom/zones 占比/median/median_pct，
      以及（若存在 indices）最新每指数每指标的 pct（6 位小数舍入）与 zone；
    * ``float_tol=1e-9`` 用于 history 的 median/median_pct 等全精度数值；
      ``ratio_tol=1e-6`` 用于 number_manifest 中按 6 位小数舍入的占比/百分位。
    * ``max_abs_diff`` 为全部数值比较的最大绝对差（逐字段见
      ``max_abs_diff_by_field``；其中 history.median/history.median_pct 可用
      来确认逐位一致）。
    """
    if isinstance(inputs, (str, pathlib.Path)):
        try:
            inputs = load_inputs(inputs)
        except Exception as exc:  # noqa: BLE001
            return _error_result(f"冻结输入不可读：{type(exc).__name__}: {exc}")
    try:
        stats = validate_inputs(inputs)
    except Exception as exc:  # noqa: BLE001
        return _error_result(f"冻结输入校验失败：{type(exc).__name__}: {exc}")

    params = inputs["params"]
    checks: list[dict[str, Any]] = []
    bad: list[str] = []
    bad_count = 0
    field_max: dict[str, float] = {}

    def add_check(cid: str, ok: bool, **extra: Any) -> None:
        row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
        row.update(extra)
        checks.append(row)

    def add_bad(message: str) -> None:
        nonlocal bad_count
        bad_count += 1
        if len(bad) < max_bad:
            bad.append(message)

    add_check("inputs.valid", True,
              indices=stats["indices"], points=stats["points"],
              valid_points=stats["valid_points"], missing_points=stats["missing_points"])

    # ---- 读入清单（支持 dict 或路径）
    try:
        hm_obj = (_read_json_maybe_gz(history_manifest)
                  if isinstance(history_manifest, (str, pathlib.Path)) else history_manifest)
    except Exception as exc:  # noqa: BLE001
        add_check("history.manifest", False, error=f"{type(exc).__name__}: {exc}")
        return _finish_verify(checks, {}, field_max, bad, bad_count, inputs, stats=stats,
                              backend=None, message=f"history_manifest 不可读：{exc}",
                              tolerances={"float_tol": float_tol, "ratio_tol": ratio_tol})
    if not isinstance(hm_obj, Mapping):
        add_check("history.manifest", False, error="history_manifest 必须是 mapping")
        return _finish_verify(checks, {}, field_max, bad, bad_count, inputs, stats=stats,
                              backend=None, message="history_manifest 必须是 mapping",
                              tolerances={"float_tol": float_tol, "ratio_tol": ratio_tol})

    if isinstance(hm_obj.get("history"), Mapping):
        hist = hm_obj["history"]
        hm_date = hm_obj.get("date")
    else:
        hist = hm_obj
        hm_date = None
    if not isinstance(hist, Mapping):
        add_check("history.structure", False, error="history 必须是 mapping")
        return _finish_verify(checks, {}, field_max, bad, bad_count, inputs, stats=stats,
                              backend=None, message="history 必须是 mapping",
                              tolerances={"float_tol": float_tol, "ratio_tol": ratio_tol})

    nm_obj: Mapping[str, Any] | None = None
    if number_manifest is not None:
        try:
            tmp_nm = (_read_json_maybe_gz(number_manifest)
                      if isinstance(number_manifest, (str, pathlib.Path)) else number_manifest)
        except Exception as exc:  # noqa: BLE001
            add_check("number_manifest.readable", False, error=f"{type(exc).__name__}: {exc}")
            tmp_nm = None
        if tmp_nm is not None and not isinstance(tmp_nm, Mapping):
            add_check("number_manifest.readable", False, error="number_manifest 必须是 mapping")
            tmp_nm = None
        nm_obj = tmp_nm
    need_latest = bool(isinstance(nm_obj, Mapping) and "indices" in nm_obj)

    try:
        route = _pick_backend(backend)
        result = _recompute_validated(inputs, route, need_latest, stats)
    except Exception as exc:  # noqa: BLE001
        add_check("recompute", False, error=f"{type(exc).__name__}: {exc}")
        return _finish_verify(checks, {}, field_max, bad, bad_count, inputs, stats=stats,
                              backend=None, message=f"重算异常：{type(exc).__name__}: {exc}",
                              tolerances={"float_tol": float_tol, "ratio_tol": ratio_tol})
    add_check("recompute", True, backend=route, final_end=result["date"],
              rows_total=result["coverage"]["rows_total"])

    if hm_date is not None and hm_date != result["date"]:
        add_bad(f"history.date：冻结重算 {result['date']!r} != manifest {hm_date!r}")
        add_check("history.date", False, expected=result["date"], got=hm_date)
    elif hm_date is not None:
        add_check("history.date", True, date=result["date"])

    # ---- 全市场合并口径：三指标同一池、同一共同日期轴，绝不能是分市场多套
    areas = sorted({str(e["area"]) for e in inputs["indices"]})
    scope_ok = (
        params.get("market_scope") == MARKET_SCOPE
        and params.get("date_axis_policy") == _axis_policy_for(str(inputs.get("axis_source")))
        and set(hist.keys()) == set(METRICS)
        and result["coverage"].get("areas") == areas
        and result["market_scope"] == MARKET_SCOPE
    )
    if not scope_ok:
        add_bad("scope.single_global_pool：输入/历史不是全市场合并的三指标单池结构")
    add_check("scope.single_global_pool", scope_ok,
              market_scope=params.get("market_scope"),
              date_axis_policy=params.get("date_axis_policy"),
              axis_source=inputs.get("axis_source"), areas=areas,
              multi_area_days=result["coverage"].get("multi_area_days"))

    # ---- 可选 production 摘要核对（不再有部分日裁剪；每指标实际末端独立保留）
    prod = inputs.get("production")
    if isinstance(prod, Mapping):
        if "final_end" in prod:
            ok = prod.get("final_end") == result["date"]
            if not ok:
                add_bad(f"production.final_end：重算 {result['date']!r} != 冻结 {prod.get('final_end')!r}")
            add_check("production.final_end", ok, expected=result["date"],
                      got=prod.get("final_end"))
        if "end_by_metric" in prod:
            got_ends = prod.get("end_by_metric")
            ok = isinstance(got_ends, Mapping) and dict(got_ends) == result["end_by_metric"]
            if not ok:
                add_bad(f"production.end_by_metric：重算 {result['end_by_metric']!r} != 冻结 {got_ends!r}")
            add_check("production.end_by_metric", ok,
                      expected=result["end_by_metric"], got=got_ends)
        legacy_partial = prod.get("partial_dates")
        if legacy_partial:
            add_bad("production.partial_dates 非空：旧分位裁剪摘要已停用，必须保留实际交易日")
            add_check("production.tail_policy", False, legacy_partial_dates=legacy_partial)
    add_check("production.tail_policy",
              params.get("tail_policy") == TAIL_POLICY
              and params.get("final_alignment") == METRIC_TAIL_POLICY,
              tail_policy=params.get("tail_policy"),
              final_alignment=params.get("final_alignment"))

    def cmp_float(got: Any, exp: Any, *, tol: float, field: str, loc: str) -> bool:
        if got is None or exp is None:
            if got is None and exp is None:
                return True
            add_bad(f"{loc} {field}: expected {exp!r}, got {got!r}")
            return False
        if isinstance(got, bool) or not isinstance(got, (int, float)):
            add_bad(f"{loc} {field}: manifest 非数字 {got!r}")
            return False
        fg = float(got)
        if not math.isfinite(fg):
            add_bad(f"{loc} {field}: manifest 非有限数 {got!r}")
            return False
        diff = abs(fg - float(exp))
        field_max[field] = max(field_max.get(field, 0.0), diff)
        if diff > tol:
            add_bad(f"{loc} {field}: abs_diff={diff:.6g} > {tol:g} "
                    f"(expected {exp!r}, got {fg!r})")
            return False
        return True

    def is_int(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    # ---- 逐指标逐日 history 核对
    history_rows_compared = 0
    metric_checks: list[dict[str, Any]] = []
    for metric in METRICS:
        exp_rows = result["history"][metric]
        got_rows = hist.get(metric)
        start_bad = bad_count
        if not isinstance(got_rows, list):
            add_bad(f"history.{metric} 缺失或不是列表")
            add_check(f"history.{metric}", False, expected_rows=len(exp_rows),
                      got_rows=None)
            continue
        exp_dates = [r["date"] for r in exp_rows]
        got_dates = [r.get("date") if isinstance(r, Mapping) else None for r in got_rows]
        dates_ok = got_dates == exp_dates
        if not dates_ok:
            first = next((i for i, (a, b) in enumerate(zip(exp_dates, got_dates))
                          if a != b), min(len(exp_dates), len(got_dates)))
            add_bad(f"history.{metric}.date 序列不一致：len {len(got_dates)} vs {len(exp_dates)}"
                    f"，首个差异下标 {first}")
        got_by_date: dict[str, Mapping[str, Any]] = {}
        duplicates = 0
        for r in got_rows:
            if isinstance(r, Mapping) and isinstance(r.get("date"), str):
                if r["date"] in got_by_date:
                    duplicates += 1
                got_by_date[r["date"]] = r
        if duplicates:
            add_bad(f"history.{metric}: 重复日期 {duplicates} 行")
        compared = 0
        for r_exp in exp_rows:
            d = r_exp["date"]
            r_got = got_by_date.get(d)
            if r_got is None:
                add_bad(f"history.{metric} {d}: 缺行")
                continue
            compared += 1
            loc = f"history.{metric} {d}"
            gd = r_got.get("denom")
            if not is_int(gd) or gd != r_exp["denom"]:
                add_bad(f"{loc} denom: expected {r_exp['denom']!r}, got {gd!r}")
            gz = r_got.get("zones")
            if (not isinstance(gz, (list, tuple)) or len(gz) != 5
                    or any(not is_int(x) for x in gz) or list(gz) != r_exp["zones"]):
                add_bad(f"{loc} zones: expected {r_exp['zones']!r}, got {gz!r}")
            if "area_counts" in r_got:
                gac = r_got.get("area_counts")
                if (not isinstance(gac, Mapping)
                        or {str(k): v for k, v in gac.items()} != dict(r_exp.get("area_counts") or {})):
                    add_bad(f"{loc} area_counts: expected {r_exp.get('area_counts')!r}, got {gac!r}")
            if "areas" in r_got and list(r_got.get("areas") or []) != list(r_exp.get("areas") or []):
                add_bad(f"{loc} areas: expected {r_exp.get('areas')!r}, got {r_got.get('areas')!r}")
            ac_exp = r_exp.get("area_counts") or {}
            a_h_two = int(ac_exp.get("cn") or 0) > 0 and int(ac_exp.get("hk") or 0) > 0
            sd_metric = result.get("stats_day_by_metric", {}).get(metric)
            try:
                import valuation_window as _vw_oracle
                both_open = (_vw_oracle.market_open("cn", d) is True
                             and _vw_oracle.market_open("hk", d) is True)
            except Exception:  # noqa: BLE001
                both_open = False
            exp_main = bool(sd_metric and d <= sd_metric and a_h_two and both_open)
            if "a_h_two_markets" in r_got and bool(r_got.get("a_h_two_markets")) != a_h_two:
                add_bad(f"{loc} a_h_two_markets: expected {a_h_two!r}, got {r_got.get('a_h_two_markets')!r}")
            if "in_main_stats" in r_got and bool(r_got.get("in_main_stats")) != exp_main:
                add_bad(f"{loc} in_main_stats：默认图每日须A/H真实开市、双方有效计入>0且在统计日内；"
                        f"expected {exp_main!r}, got {r_got.get('in_main_stats')!r}")
            if "main_relation" in r_got:
                exp_rel = ("main" if exp_main else
                           "no_main_stats_day" if not sd_metric else
                           "after_stats_day" if d > sd_metric else
                           "before_stats_day_market_closed" if not both_open else
                           "before_stats_day_missing_a_or_hk")
                if str(r_got.get("main_relation") or "") != exp_rel:
                    add_bad(f"{loc} main_relation: expected {exp_rel!r}, got {r_got.get('main_relation')!r}")
            if "tail_stats" in r_got:
                exp_tail = bool((not sd_metric) or d > sd_metric)
                if bool(r_got.get("tail_stats")) != exp_tail:
                    add_bad(f"{loc} tail_stats: expected {exp_tail!r}, got {r_got.get('tail_stats')!r}")
            if "both_markets_open" in r_got and bool(r_got.get("both_markets_open")) != both_open:
                add_bad(f"{loc} both_markets_open: expected {both_open!r}, got {r_got.get('both_markets_open')!r}")
            cmp_float(r_got.get("median"), r_exp["median"], tol=float_tol,
                      field="history.median", loc=loc)
            cmp_float(r_got.get("median_pct"), r_exp["median_pct"], tol=float_tol,
                      field="history.median_pct", loc=loc)
        exp_set = set(exp_dates)
        extra = sorted(set(got_by_date) - exp_set)
        if extra:
            add_bad(f"history.{metric}: 多出日期 {extra[:5]}"
                    + (f" 等 {len(extra)} 个" if len(extra) > 5 else ""))
        row_ok = (dates_ok and duplicates == 0 and not extra
                  and len(got_rows) == len(exp_rows))
        metric_ok = row_ok and bad_count == start_bad
        history_rows_compared += compared
        check = {
            "id": f"history.{metric}",
            "ok": metric_ok,
            "expected_rows": len(exp_rows),
            "got_rows": len(got_rows),
            "rows_compared": compared,
            "bad": bad_count - start_bad,
            "max_abs_diff": max((field_max.get("history.median", 0.0),
                                 field_max.get("history.median_pct", 0.0))),
        }
        metric_checks.append(check)
        add_check(check["id"], check["ok"],
                  **{k: v for k, v in check.items() if k not in ("id", "ok")})

    # 不暗删尾：逐指标实际末日必须与冻结输入独立重算的最后一行一致；
    # 任何 95% 阈值、三指标最小末日截断或空尾都会使末尾日期不同并失败。
    got_ends: dict[str, str] = {}
    for metric in METRICS:
        got_rows = hist.get(metric)
        got_ends[metric] = (
            str(got_rows[-1].get("date") or "")
            if isinstance(got_rows, list) and got_rows and isinstance(got_rows[-1], Mapping)
            else "")
    tail_ok = (got_ends == result["end_by_metric"]
               and params.get("tail_policy") == TAIL_POLICY
               and params.get("final_alignment") == METRIC_TAIL_POLICY)
    if not tail_ok:
        add_bad(f"history.tail_preserved：重算末日 {result['end_by_metric']!r} != manifest {got_ends!r}")
    add_check("history.tail_preserved", tail_ok,
              expected=result["end_by_metric"], got=got_ends,
              tail_policy=params.get("tail_policy"))
    if any(k in hm_obj for k in ("latest_stats_day", "stats_day_by_metric")):
        hs_ok = (hm_obj.get("latest_stats_day") == result["latest_stats_day"]
                 and isinstance(hm_obj.get("stats_day_by_metric"), Mapping)
                 and {k: v for k, v in (hm_obj.get("stats_day_by_metric") or {}).items()}
                 == result["stats_day_by_metric"])
        if not hs_ok:
            add_bad("history.stats_day：history_manifest 的统计日/逐指标统计日与独立重算不一致")
        add_check("history.stats_day", hs_ok,
                  expected={"latest_stats_day": result["latest_stats_day"],
                            "stats_day_by_metric": result["stats_day_by_metric"]},
                  got={"latest_stats_day": hm_obj.get("latest_stats_day"),
                       "stats_day_by_metric": hm_obj.get("stats_day_by_metric")})

    # ---- number_manifest：最新占比/中位数/中位分位/可选逐指数最新分位
    latest_metrics_compared = 0
    latest_indices_expected = 0
    latest_indices_compared = 0
    if number_manifest is not None and nm_obj is None:
        # 上面已记录 readable 失败；此处补一个失败检查使 ok=False
        add_check("number_manifest.latest", False, error="number_manifest 不可读")
    elif nm_obj is not None:
        nm_date = nm_obj.get("date")
        if nm_date is not None:
            ok = nm_date == result["date"]
            if not ok:
                add_bad(f"number_manifest.date：{nm_date!r} != 重算 {result['date']!r}")
            add_check("number_manifest.date", ok, expected=result["date"], got=nm_date)
        nm_ends = nm_obj.get("end_by_metric")
        ends_ok = isinstance(nm_ends, Mapping) and dict(nm_ends) == result["end_by_metric"]
        if not ends_ok:
            add_bad(f"number_manifest.end_by_metric：{nm_ends!r} != 重算 {result['end_by_metric']!r}")
        add_check("number_manifest.ends", ends_ok,
                  expected=result["end_by_metric"], got=nm_ends)
        nm_metrics = nm_obj.get("metrics")
        start_bad = bad_count
        if not isinstance(nm_metrics, Mapping):
            add_bad("number_manifest.metrics 缺失或不是 mapping")
            add_check("number_manifest.latest", False)
        else:
            for metric in METRICS:
                rec = nm_metrics.get(metric)
                rows = result["history"][metric]
                last = rows[-1] if rows else None
                loc = f"number_manifest.latest {metric}"
                if not isinstance(rec, Mapping):
                    add_bad(f"{loc}: 缺失或不是 mapping")
                    continue
                if last is None:
                    if rec.get("denom") != 0:
                        add_bad(f"{loc} denom: 期望 0，got {rec.get('denom')!r}")
                    if rec.get("zones") not in ([], None):
                        add_bad(f"{loc} zones: 期望 []，got {rec.get('zones')!r}")
                    if rec.get("date") not in (None, ""):
                        add_bad(f"{loc} date: 无行时期望空，got {rec.get('date')!r}")
                    if rec.get("counts") not in ([], None):
                        add_bad(f"{loc} counts: 无行时期望 []，got {rec.get('counts')!r}")
                    continue
                latest_metrics_compared += 1
                if rec.get("date") != last["date"]:
                    add_bad(f"{loc} date: expected {last['date']!r}, got {rec.get('date')!r}")
                gd = rec.get("denom")
                if not is_int(gd) or gd != last["denom"]:
                    add_bad(f"{loc} denom: expected {last['denom']!r}, got {gd!r}")
                gc = rec.get("counts")
                if (not isinstance(gc, (list, tuple)) or len(gc) != 5
                        or any(not is_int(x) or x < 0 for x in gc)
                        or list(gc) != last["zones"]):
                    add_bad(f"{loc} counts: expected {last['zones']!r}, got {gc!r}")
                elif is_int(gd) and sum(gc) != gd:
                    add_bad(f"{loc} counts 之和 {sum(gc)} != denom {gd}")
                gz = rec.get("zones")
                if not isinstance(gz, (list, tuple)) or len(gz) != 5:
                    add_bad(f"{loc} zones 长度/类型非法：{gz!r}")
                else:
                    exp_ratios = [z / last["denom"] for z in last["zones"]]
                    for idx, (gval, exp_ratio) in enumerate(zip(gz, exp_ratios)):
                        if isinstance(gval, bool) or not isinstance(gval, (int, float)) \
                                or not math.isfinite(float(gval)):
                            add_bad(f"{loc} zones[{idx}] 非数字：{gval!r}")
                            continue
                        diff = abs(float(gval) - exp_ratio)
                        field_max["number_manifest.zones"] = max(
                            field_max.get("number_manifest.zones", 0.0), diff)
                        if diff > ratio_tol:
                            add_bad(f"{loc} zones[{idx}] 占比: abs_diff={diff:.6g} > "
                                    f"{ratio_tol:g} (expected {exp_ratio!r}, got {gval!r})")
                cmp_float(rec.get("median"), last["median"], tol=float_tol,
                          field="number_manifest.median", loc=loc)
                cmp_float(rec.get("median_pct"), last["median_pct"], tol=float_tol,
                          field="number_manifest.median_pct", loc=loc)
            add_check("number_manifest.latest", bad_count == start_bad,
                      metrics_compared=latest_metrics_compared)

        # ---- 新口径：全市场估值分布最新统计日、逐指标统计日与默认图 KPI
        if any(k in nm_obj for k in ("latest_stats_day", "stats_day_by_metric",
                                     "main_metrics", "stats_day_status")):
            start_bad = bad_count
            if nm_obj.get("latest_stats_day") != result["latest_stats_day"]:
                add_bad(f"number_manifest.latest_stats_day：{nm_obj.get('latest_stats_day')!r} "
                        f"!= 重算 {result['latest_stats_day']!r}")
            got_by = nm_obj.get("stats_day_by_metric")
            if (not isinstance(got_by, Mapping)
                    or {k: v for k, v in got_by.items()} != result["stats_day_by_metric"]):
                add_bad(f"number_manifest.stats_day_by_metric：{got_by!r} "
                        f"!= 重算 {result['stats_day_by_metric']!r}")
            if nm_obj.get("stats_day_status") not in (None, result["stats_day_status"]):
                add_bad(f"number_manifest.stats_day_status：{nm_obj.get('stats_day_status')!r} "
                        f"!= 重算 {result['stats_day_status']!r}")
            add_check("number_manifest.stats_day", bad_count == start_bad,
                      latest_stats_day=result["latest_stats_day"],
                      stats_day_by_metric=result["stats_day_by_metric"],
                      stats_day_status=result["stats_day_status"])
        if "main_metrics" in nm_obj:
            start_bad = bad_count
            got_main = nm_obj.get("main_metrics")
            if not isinstance(got_main, Mapping):
                add_bad("number_manifest.main_metrics 缺失或不是 mapping")
            else:
                for metric in METRICS:
                    rec = got_main.get(metric)
                    sd = result["stats_day_by_metric"].get(metric)
                    exp_rows = result["history"][metric]
                    exp_main = next((r for r in exp_rows if r["date"] == sd), None) if sd else None
                    loc = f"number_manifest.main_metrics {metric}"
                    if exp_main is None:
                        if isinstance(rec, Mapping) and rec.get("denom") not in (0, None):
                            add_bad(f"{loc}: 无默认图行但 denom={rec.get('denom')!r}")
                        continue
                    if not isinstance(rec, Mapping):
                        add_bad(f"{loc}: 缺失或不是 mapping")
                        continue
                    if rec.get("date") != exp_main["date"]:
                        add_bad(f"{loc} date: expected {exp_main['date']!r}, got {rec.get('date')!r}")
                    if rec.get("denom") != exp_main["denom"]:
                        add_bad(f"{loc} denom: expected {exp_main['denom']!r}, got {rec.get('denom')!r}")
                    if (not isinstance(rec.get("counts"), (list, tuple))
                            or list(rec.get("counts") or []) != exp_main["zones"]):
                        add_bad(f"{loc} counts: expected {exp_main['zones']!r}, got {rec.get('counts')!r}")
                    gz = rec.get("zones")
                    if not isinstance(gz, (list, tuple)) or len(gz) != 5:
                        add_bad(f"{loc} zones 长度/类型非法：{gz!r}")
                    else:
                        for idx, (gval, zcnt) in enumerate(zip(gz, exp_main["zones"])):
                            try:
                                diff = abs(float(gval) - zcnt / exp_main["denom"])
                            except (TypeError, ValueError, ZeroDivisionError):
                                add_bad(f"{loc} zones[{idx}] 非数字：{gval!r}")
                                continue
                            field_max["number_manifest.main_zones"] = max(
                                field_max.get("number_manifest.main_zones", 0.0), diff)
                            if diff > ratio_tol:
                                add_bad(f"{loc} zones[{idx}] 占比误差 {diff:.6g} > {ratio_tol:g}")
                    cmp_float(rec.get("median"), exp_main["median"], tol=float_tol,
                              field="number_manifest.main_median", loc=loc)
                    cmp_float(rec.get("median_pct"), exp_main["median_pct"], tol=float_tol,
                              field="number_manifest.main_median_pct", loc=loc)
            add_check("number_manifest.main_stats", bad_count == start_bad,
                      latest_stats_day=result["latest_stats_day"],
                      main_metrics_compared=len([m for m in METRICS
                                                 if result["stats_day_by_metric"].get(m)]))

        if "indices" in nm_obj:
            start_bad = bad_count
            nm_indices = nm_obj.get("indices")
            if not isinstance(nm_indices, list):
                add_bad("number_manifest.indices 不是列表")
                add_check("number_manifest.indices", False)
            else:
                actual: dict[tuple[str, str], Mapping[str, Any]] = {}
                seen_indices: set[str] = set()
                for item in nm_indices:
                    if not isinstance(item, Mapping):
                        add_bad("number_manifest.indices 项不是 mapping")
                        continue
                    key = f"{item.get('area')}:{item.get('code')}"
                    seen_indices.add(key)
                    mset = item.get("metrics")
                    if isinstance(mset, Mapping):
                        for metric, rec in mset.items():
                            if metric in METRICS:
                                actual[(key, metric)] = rec
                expected: dict[tuple[str, str], Mapping[str, Any]] = {}
                for key, recs in (result.get("latest") or {}).items():
                    for metric, rec in recs.items():
                        expected[(key, metric)] = rec
                latest_indices_expected = len(expected)
                expected_index_keys = {f"{e['area']}:{e['code']}"
                                       for e in inputs["indices"]}
                if seen_indices != expected_index_keys:
                    add_bad(
                        "number_manifest.indices 指数集合不一致："
                        f"missing={sorted(expected_index_keys - seen_indices)[:5]} "
                        f"extra={sorted(seen_indices - expected_index_keys)[:5]}")
                missing = sorted(set(expected) - set(actual))
                extra = sorted(set(actual) - set(expected))
                if missing:
                    add_bad(f"number_manifest.indices 缺失最新分位项 {missing[:5]}"
                            + (f" 等 {len(missing)} 个" if len(missing) > 5 else ""))
                if extra:
                    add_bad(f"number_manifest.indices 多出最新分位项 {extra[:5]}"
                            + (f" 等 {len(extra)} 个" if len(extra) > 5 else ""))
                compared = 0
                for pair in sorted(set(expected) & set(actual)):
                    key, metric = pair
                    rec = actual[pair]
                    exp = expected[pair]
                    if not isinstance(rec, Mapping):
                        add_bad(f"number_manifest.indices {key} {metric}: 不是 mapping")
                        continue
                    compared += 1
                    loc = f"number_manifest.indices {key} {metric}"
                    if rec.get("date") != exp["date"]:
                        add_bad(f"{loc} date: expected {exp['date']!r}, got {rec.get('date')!r}")
                    gp = rec.get("pct")
                    if isinstance(gp, bool) or not isinstance(gp, (int, float)) \
                            or not math.isfinite(float(gp)):
                        add_bad(f"{loc} pct 非数字：{gp!r}")
                    else:
                        diff = abs(float(gp) - float(exp["pct"]))
                        field_max["number_manifest.indices.pct"] = max(
                            field_max.get("number_manifest.indices.pct", 0.0), diff)
                        if diff > ratio_tol:
                            add_bad(f"{loc} pct: abs_diff={diff:.6g} > {ratio_tol:g} "
                                    f"(expected {exp['pct']!r}, got {gp!r})")
                    gzone = rec.get("zone")
                    if not is_int(gzone) or gzone != exp["zone"]:
                        add_bad(f"{loc} zone: expected {exp['zone']!r}, got {gzone!r}")
                latest_indices_compared = compared
                add_check("number_manifest.indices", bad_count == start_bad,
                          expected_entries=latest_indices_expected,
                          compared=compared,
                          got_index_items=len(nm_indices))

    coverage = dict(result["coverage"])
    coverage.update({
        "end_by_metric": result["end_by_metric"],
        "history_rows_compared": history_rows_compared,
        "latest_metrics_compared": latest_metrics_compared,
        "latest_indices_expected": latest_indices_expected,
        "latest_indices_compared": latest_indices_compared,
        "checks_total": len(checks) + 1,
        "checks_passed": sum(1 for c in checks if c["ok"]),
        "bad_count": bad_count,
    })
    return _finish_verify(checks, coverage, field_max, bad, bad_count,
                          inputs, stats=stats, backend=route, result=result,
                          tolerances={"float_tol": float_tol, "ratio_tol": ratio_tol})


def _finish_verify(checks: list[dict[str, Any]], coverage: dict[str, Any],
                   field_max: dict[str, float], bad: list[str], bad_count: int,
                   inputs: Any, *, stats: Mapping[str, Any], backend: str | None,
                   result: Mapping[str, Any] | None = None,
                   message: str | None = None,
                   tolerances: Mapping[str, float] | None = None) -> dict[str, Any]:
    if message is not None and bad_count == 0:
        # 早退路径：把 message 计入 bad（若调用方尚未计入）
        bad.append(message)
        bad_count = 1
    checks_total = len(checks)
    checks_passed = sum(1 for c in checks if c["ok"])
    if coverage:
        coverage["checks_total"] = checks_total
        coverage["checks_passed"] = checks_passed
        coverage["bad_count"] = bad_count
    final_end = result.get("final_end") if result else None
    return {
        "schema": VERIFY_SCHEMA,
        "ok": bool(checks and checks_passed == checks_total and bad_count == 0),
        "checks": checks,
        "coverage": coverage,
        "max_abs_diff": max(field_max.values()) if field_max else 0.0,
        "max_abs_diff_by_field": dict(field_max),
        "bad": bad,
        "bad_count": bad_count,
        "tolerances": dict(tolerances or {"float_tol": 1e-9, "ratio_tol": 1e-6}),
        "final_end": final_end,
        "backend": backend,
    }
