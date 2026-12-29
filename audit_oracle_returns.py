#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v464 独立 oracle：C4/C5 收益明细 + C6（规划财务 C5）收益/财务字段复核。

本模块是独立复核模块，**不导入** ``screen``、``stats.criteria``、
``stats.stats_hold``、``stats.percentile``、``fs_gaps``、``contracts`` 等生产
计算/取数模块；只共用纯字段映射表 :mod:`financial_fields`（无生产计算逻辑），
C6 终态只复用同样独立的真值表 :mod:`calc_oracle`。纯函数层不做 IO；
``build_*_from_cache`` 只是把已冻结的原始缓存适配成显式输入。

一、C4 / C5 收益明细（``return_oracle_inputs``）
--------------------------------------------------
输入 schema ``iia-screen-return-oracle-inputs/1``::

    {
      "schema": "iia-screen-return-oracle-inputs/1",
      "params": {"low_zone": 0.20, "zone_gate_low": 0.20, "zone_gate_high": 0.80,
                 "warmup": 100, "current_window": 0.025, "max_quarters": 8,
                 "trade_cost": 0.001, "min_low_metrics": 2},
      "indices": {
        "cn:930604": {
          "area": "cn", "code": "930604",
          "dates": ["2005-01-04", ...],      # 升序交易日，长度 n（原始日频日期轴）
          "cp": [..., ...],                  # 长度 n；指数收盘点位（T+1 买入 / 到期退出）
          "r_cp": [..., ...],                # 可选，长度 n；全收益点位（算 avg_total_ret/avg_div）
          "pe": [..., ...], "pb": [...], "ps": [...],   # 长度 n 的原始估值序列（含 null）
          "annual_fee": 0.006,               # 必需：年费率的小数（0.6% -> 0.006）
          "etf_fee_pct": 0.6,                # 可选出处；与 annual_fee 必须一致
          "fin_points": [                    # 可选；只有生产确实给该指数传了 fundamental_lookup 才带
            {"period": "2025-12-31", "reportDate": "2026-04-30",
             "visible_from": "2026-04-30", "reportType": "annual_report",
             "np_ttm": ..., "equity": ..., "revenue_ttm": ...}
          ]
        }
      }
    }

冻结时必须保留 ``params`` 的实际取值（不能只存结果）。``pe/pb/ps`` 缺失日必须
保留 null 占位，不能前填/后填。独立复算内容：

* 扩张窗口估值分位（累计 100 个有效观测暖机、非负在前负值在后、并列平均秩、缺失日 None）；
* 分区门控 mask（保留满 100 行保护；历史曾 <= low 且 > high 才生效，不额外延迟首个分位）；
* C5：门控后分位 <=20% 的低区样本；C4：当前分位窗口 ``[max(0,cur-w), min(low,cur+w)]``
  内（闭区间）的样本；
* T+1 交易日收盘买入（严格晚于信号日）；持有 3N 个自然月，落点顺延到下一交易日；
* 价格简单收益 ``cp1/cp0-1``；EV 均值/中位、成本 ``annual_fee*N/4 + trade_cost``、
  净均值/净中位、真实中位净收益、best_pair / passed / reason / flags / quarters；
* 可选全收益 ``r_cp`` 的 avg_total_ret / avg_div；可选 ``fin_points`` 的
  ``_fund_lookup`` 归因（fund / residual / price / actual_price 贡献）；
* 入选行 ``a_speed``（用本模块自己重算出的 c4 quarters/best_pair，不读生产 c4）。

二、C6 财务（``c6_oracle_inputs``）
------------------------------------
输入 schema ``iia-screen-c6-oracle-inputs/1``::

    {
      "schema": "iia-screen-c6-oracle-inputs/1",
      "indices": {
        "cn:930604": {
          "area": "cn", "code": "930604",
          "as_of": "2026-12-18",                 # 日频截止日 = PIT 可见性截止
          "low_metrics": ["PE", "PB", "PS"],      # c5_financial_growth 收到的当前低区指标
          "fin_points": [                         # normalize_fin 之后、补齐 B 之后的最终点
            {"period": "2026-06-30", "reportDate": "2026-08-25",
             "visible_from": "2026-08-25", "reportType": "interim_report",
             "np_ttm": ..., "equity": ..., "revenue_ttm": ...}
          ],
          "gap_request": {                        # 有缺口查询时必需
            "fs_table_type": "non_financial",
            "metrics": ["q.ps.npatoshopc.ttm", "q.bs.tetoshopc.t",
                        "q.ps.toi.ttm"],
            "url": "https://open.lixinger.com/api/cn/index/fs/non_financial"
          },
          "gap_observations": {                   # 键=缺失季度 iso；不存在该键=没有做过定向核查
            "2026-03-31": {"outcome": "empty", "raw_rows": 0, "raw_sha256": "..."},
            "2026-06-30": {"outcome": "no_data"},
            "2026-09-30": {"outcome": "error", "error_detail": "TimeoutError:..."},
            "2025-09-30": {"outcome": "rows", "raw_rows": 2, "raw_sha256": "...",
                           "rows": [ {原始 q.* 响应行或归一化候选行}, ... ]}
          },
          "daily": [{"date": "...", "mc": ..., "pb": ...}]   # 可选：equity 缺失时的 mc/pb 回退
        }
      }
    }

``outcome`` 的独立含义：
* ``empty``：请求成功但没有返回可匹配该季度的记录（H/E 由报告期是否 6/12 月决定）；
* ``no_data``：数据源抛 ``_NoData``（同样 H/E，detail 措辞不同）；
* ``error``：非 ``_NoData`` 异常（D，不冒充未披露）；
* ``rows``：请求成功并返回了候选行；本模块自己重跑报告类型/reportDate/字段检查、
  多版本取最早 reportDate、更早空壳 C 判定，得到 B/C/H/E；
  独立判为 B 的原始行会像生产 ``resolve_financial_gaps`` 一样回填进本次复算的
  可见财务点；C/H/E/D 不回填；
* ``reported_state`` 只给已分类 state、没有原始行：标记为 unsupported，不算通过；
  ``outcome=rows`` 但 ``rows`` 缺失同样 unsupported（不能靠删字段伪装通过）。

``raw_sha256`` 是生产 fs_gaps 对完整响应对象的规范哈希
``sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True))``；可选
``raw_response`` 存在时会重算并校验该哈希，且校验 ``rows`` 与 ``raw_response.data``
一致（v465 生产对非空 rows 会同时冻结 raw_response）。P1a 原始回执/raw 字节的交叉绑定见
``bind_c6_to_p1a(c6_inputs, receipts_or_ledger)``：按查询 stockCodes /
startDate / endDate / metricsList / endpoint 定位 index_fs txn，用归档 raw
正文重算 wire/decoded/规范对象哈希并与本字段对齐、校验冻结 rows 等于 raw 正文的
data；篡改任一环节返回 ok=False。

本模块独立重算 PIT（visible_from<=as_of，同报告期只取最早可见版本）、G 异常检测
（相邻实际报告期三项同时 >50% 下滑，自首次异常期向后的报告期全部传播标记）、
两期值 metric_pairs / parts / streaks / detail、缺口状态与 evidence_id
（``sha256(f"{key}|{state}|{raw_sha256}")[:16]``）、passed/status/reason、
oracle_inputs/oracle_expected；终态优先级用独立真值表 :mod:`calc_oracle` 判定。

三、聚合入口
------------
``evaluate_returns_fin_oracles(results, inputs)``，其中 ``inputs`` 形如::

    {"return_oracle_inputs": {...}, "c6_oracle_inputs": {...}}

返回 ``{"checks": [{"id","ok","bad","detail"}...],
"coverage": {...}, "unsupported": [...]}``。``results`` 可为整个
``results.json`` 对象（含 rows）或 rows 列表。某个应有输入未冻结 → 计入
uncovered；某个可选输入未冻结但生产值非空 → 计入 unsupported（不误判 bad，
但对应 check 不通过并降低覆盖）。

当前 v463 生产已冻结的 ``oracle_inputs.json.gz`` 只有 PE/PB/PS 原始序列与日期，
没有 cp/r_cp/费率/分位口径参数/财务原始点/缺口回执；因此生产需新增冻结本模块
两类输入（或用 ``build_*_from_cache`` 从冻结缓存生成）。``report_oracle_checks.py``
的接入由 lead 完成，本模块不修改生产器。
"""
from __future__ import annotations

import bisect
import calendar
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import pathlib
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import calc_oracle as CO
import financial_fields

__all__ = [
    "RETURN_INPUT_SCHEMA",
    "C6_INPUT_SCHEMA",
    "DEFAULT_RETURN_PARAMS",
    "GAP_QUERY_METRICS",
    "gap_query_metrics",
    "GAP_MARKER",
    "DATA_ANOMALY_LABEL",
    "OracleInputError",
    "OracleUnsupported",
    "expanding_percentiles_missing",
    "zone_gate_mask",
    "recompute_returns_index",
    "recompute_c6_index",
    "compare_return_index",
    "compare_c6_index",
    "evaluate_returns_fin_oracles",
    "build_return_inputs_from_cache",
    "build_c6_inputs_from_cache",
    "build_oracle_inputs_from_cache",
    "bind_c6_to_p1a",
]

RETURN_INPUT_SCHEMA = "iia-screen-return-oracle-inputs/1"
C6_INPUT_SCHEMA = "iia-screen-c6-oracle-inputs/1"

DEFAULT_RETURN_PARAMS: dict[str, Any] = {
    "low_zone": 0.20,
    "zone_gate_low": 0.20,
    "zone_gate_high": 0.80,
    "warmup": 100,
    "current_window": 0.025,
    "max_quarters": 8,
    "trade_cost": 0.001,
    "min_low_metrics": 2,
}

#: 按 area 的财务请求字段（与生产 financial_fields.fin_metrics 同源）。
GAP_QUERY_METRICS: tuple[str, ...] = financial_fields.fin_metrics("cn")


def gap_query_metrics(area: str) -> tuple[str, ...]:
    """定向缺口查询的 metricsList（CN/HK/US 不同，顺序与生产一致）。"""
    return financial_fields.fin_metrics(area)

GAP_MARKER = "核查理杏仁季度数据未披露。系最新报告期日期较上一期报告期日期环比"
DATA_ANOMALY_LABEL = "数据异常待核/口径断点"
ANOMALY_REASON = (
    "相邻实际报告期营收TTM、净资产、净利润TTM同时下滑>50%，疑似样本/口径/单位断点"
)

ABS_TOL = 1e-12
REL_TOL = 1e-12

_C4C5_METRICS = ("PE", "PB", "PS")
_C6_FIELDS = {
    metric: (financial_fields.INTERNAL_FIELDS[metric],
             financial_fields.METRIC_LABELS[metric])
    for metric in _C4C5_METRICS
}
_FUND_FIELDS = frozenset({
    "fund_contrib_mean", "residual_mean", "price_contrib_mean", "actual_price_mean",
})
_TOTAL_FIELDS = frozenset({"avg_total_ret", "avg_div"})
_Q_KEYS = (
    "quarter", "n", "win_rate", "plr", "plr_med", "win_mean", "loss_mean",
    "win_median", "loss_median", "pl_inf", "avg_ret", "win_n", "loss_n", "zero_n",
    "avg_total_ret", "avg_div", "val_contrib_mean", "val_contrib_share",
    "fund_contrib_mean", "residual_mean", "price_contrib_mean", "actual_price_mean",
    "cost", "ev_mean", "ev_med", "ev_mean_net", "ev_med_net", "true_median_net",
)
_RESULT_KEYS = (
    "passed", "reason", "best_pair", "sample_days", "clips", "years",
    "current_pct", "window", "flags", "quarters",
)


class OracleInputError(ValueError):
    """调用方给了 oracle 无法安全解释的输入。"""


class OracleUnsupported(ValueError):
    """输入缺少可独立复算的原始证据（不是篡改，须在生产冻结里补齐）。"""

    def __init__(self, reason: str, fields: Sequence[str] = ()):
        super().__init__(reason)
        self.reason = reason
        self.fields = tuple(fields)


# ================================================================ 小工具
def _quarter_index(d: dt.date) -> int:
    return d.year * 4 + (d.month - 1) // 3


def _quarter_end(qidx: int) -> dt.date:
    year, q0 = divmod(qidx, 4)
    month = q0 * 3 + 3
    return dt.date(year, month, 31 if month in (3, 12) else 30)


def _missing_quarter_ends(prev: dt.date, cur: dt.date) -> list[dt.date]:
    a, b = _quarter_index(prev), _quarter_index(cur)
    if b - a <= 1:
        return []
    return [_quarter_end(q) for q in range(a + 1, b)]


def _add_months(d: dt.date, months: int) -> dt.date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def _median(values: Sequence[float]) -> float | None:
    xs = sorted(float(v) for v in values)
    n = len(xs)
    if n == 0:
        return None
    mid = n // 2
    return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0


def _try_date(value: Any) -> dt.date | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def _parse_date(value: Any, *, name: str) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    d = _try_date(value)
    if d is None:
        raise OracleInputError(f"{name} 不是合法 ISO 日期：{value!r}")
    return d


def _opt_float(value: Any, *, name: str) -> float | None:
    """审计算术输入：None 原样；拒绝 bool / NaN / inf。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise OracleInputError(f"{name} 不能是 bool")
    if isinstance(value, (int, float)):
        f = float(value)
    elif isinstance(value, str):
        try:
            f = float(value.strip())
        except ValueError as exc:
            raise OracleInputError(f"{name} 不是数值：{value!r}") from exc
    else:
        raise OracleInputError(f"{name} 类型不支持：{type(value).__name__}")
    if not math.isfinite(f):
        raise OracleInputError(f"{name} 必须是有限数：{value!r}")
    return f


def _raw_num(value: Any) -> float | None:
    """原始缓存字段解析：与生产数值清洗同口径（非法/NaN/inf -> None）。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return f


def _dig(obj: Any, path: str) -> Any:
    cur = obj
    for seg in path.split("."):
        if not isinstance(cur, Mapping) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def _normalize_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    out = dict(DEFAULT_RETURN_PARAMS)
    if params is not None:
        if not isinstance(params, Mapping):
            raise OracleInputError("params 必须是 Mapping")
        for key in DEFAULT_RETURN_PARAMS:
            if key in params:
                out[key] = params[key]
    for key in ("low_zone", "zone_gate_low", "zone_gate_high", "current_window",
                "trade_cost"):
        v = _opt_float(out[key], name=f"params.{key}")
        if v is None or v < 0:
            raise OracleInputError(f"params.{key} 必须是非负有限数")
        out[key] = v
    for key in ("warmup", "max_quarters", "min_low_metrics"):
        v = out[key]
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise OracleInputError(f"params.{key} 必须是 >=1 的整数")
    return out


# ================================================================ 独立分位
def expanding_percentiles_missing(
    values: Sequence[float | None], *, warmup: int = 100
) -> list[float | None]:
    """扩张窗口估值分位（缺失不填充）：独立实现。

      PC估值排序 ``key=(x<0, x)``（非负在前、负值在后，同号升序）；累计第 ``warmup``
    个有效观测（非缺失、非零，默认 100）才出分位；并列取平均秩 ``(lo+1+hi)/2``；
    缺失日 None 且不占有效观测、不补空行。NaN 抛 ValueError。
    """
    if values is None:
        raise OracleInputError("values 不能为 None")
    if isinstance(warmup, bool) or not isinstance(warmup, int) or warmup < 2:
        raise OracleInputError("warmup 必须是 >=2 的整数")
    out: list[float | None] = []
    ordered: list[tuple[bool, float]] = []
    for day, v in enumerate(values):
        if v is None:
            out.append(None)
            continue
        x = float(v)
        if math.isnan(x):
            raise OracleInputError(f"values[{day}] 是 NaN")
        if x == 0.0:
            out.append(None)      # PE/PB/PS 倍数为 0 无定义：按缺失跳过、不排最低
            continue
        key = (x < 0.0, x)
        bisect.insort_left(ordered, key)
        n = len(ordered)
        if n < warmup:
            out.append(None)
            continue
        lo = bisect.bisect_left(ordered, key)
        hi = bisect.bisect_right(ordered, key)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def zone_gate_mask(
    pcts: Sequence[float | None],
    *,
    warmup: int = 100,
    low: float = 0.20,
    high: float = 0.80,
) -> list[bool]:
    """估值分区门控：满 warmup 交易日后，历史曾 <=low 且曾 >high 才生效（含当日）。"""
    out = [False] * len(pcts)
    seen_lo = seen_hi = False
    for i, p in enumerate(pcts):
        if p is None:
            continue
        if p <= low:
            seen_lo = True
        if p > high:
            seen_hi = True
        out[i] = (i >= warmup - 1) and seen_lo and seen_hi
    return out


# ================================================================ C4/C5 收益
def _fundamental_lookup(pairs: Sequence[tuple[dt.date, float]]):
    """日期 -> 当时可见最新值（reportDate <= date）。

    ``pairs`` 已按报告期预先收敛为最早披露原版；同一天有多个报告期原版时
    保持传入顺序，和生产的期间排序一致。
    """
    ordered = sorted(pairs, key=lambda x: x[0])
    dates = [x[0] for x in ordered]
    vals = [x[1] for x in ordered]

    def lookup(d: dt.date) -> float | None:
        i = bisect.bisect_right(dates, d) - 1
        return vals[i] if i >= 0 else None

    return lookup


def _parse_return_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, Mapping):
        raise OracleInputError("return index entry 必须是 Mapping")
    dates_raw = entry.get("dates")
    if not isinstance(dates_raw, Sequence) or isinstance(dates_raw, (str, bytes)):
        raise OracleInputError("return entry.dates 必须是日期列表")
    if not dates_raw:
        raise OracleInputError("return entry.dates 不能为空")
    dates: list[dt.date] = []
    for i, v in enumerate(dates_raw):
        d = _parse_date(v, name=f"dates[{i}]")
        if dates and d <= dates[-1]:
            raise OracleInputError("dates 必须严格递增（去重且升序）")
        dates.append(d)
    n = len(dates)

    def same_len(name: str, required: bool = True) -> list[Any] | None:
        if name not in entry:
            if required:
                raise OracleInputError(f"return entry 缺少 {name}")
            return None
        arr = entry[name]
        if arr is None and not required:
            return None
        if not isinstance(arr, Sequence) or isinstance(arr, (str, bytes)):
            raise OracleInputError(f"entry.{name} 必须是列表")
        if len(arr) != n:
            raise OracleInputError(f"entry.{name} 长度 {len(arr)} != dates {n}")
        return list(arr)

    cp_raw = same_len("cp")
    r_cp_raw = same_len("r_cp", required=False)
    assert cp_raw is not None
    cp = [_opt_float(v, name=f"cp[{i}]") for i, v in enumerate(cp_raw)]
    r_cp = None
    if r_cp_raw is not None:
        r_cp = [_opt_float(v, name=f"r_cp[{i}]") for i, v in enumerate(r_cp_raw)]
    valuation: dict[str, list[float | None]] = {}
    for m in _C4C5_METRICS:
        raw = same_len(m.lower())
        assert raw is not None
        valuation[m] = [_opt_float(v, name=f"{m.lower()}[{i}]") for i, v in enumerate(raw)]

    if "annual_fee" in entry and entry.get("annual_fee") is not None:
        annual_fee = _opt_float(entry.get("annual_fee"), name="annual_fee")
    elif "etf_fee_pct" in entry and entry.get("etf_fee_pct") is not None:
        pct = _opt_float(entry.get("etf_fee_pct"), name="etf_fee_pct")
        assert pct is not None
        annual_fee = pct / 100.0
    else:
        raise OracleInputError("return entry 缺少 annual_fee（或 etf_fee_pct）")
    assert annual_fee is not None
    if annual_fee < 0:
        raise OracleInputError("annual_fee 不能为负")
    if entry.get("etf_fee_pct") is not None:
        pct = _opt_float(entry.get("etf_fee_pct"), name="etf_fee_pct")
        assert pct is not None
        if not math.isclose(annual_fee, pct / 100.0, rel_tol=1e-12, abs_tol=1e-12):
            raise OracleInputError(
                f"annual_fee={annual_fee} 与 etf_fee_pct={pct} 不一致")

    lookups: dict[str, Any] | None = None
    if "fin_points" in entry:
        raw_pts = entry.get("fin_points")
        if not isinstance(raw_pts, Sequence) or isinstance(raw_pts, (str, bytes)):
            raise OracleInputError("return entry.fin_points 必须是列表")
        # 同一报告期可能同时冻结初版与后续重述：独立复算必须先按报告期取
        # reportDate 最早的版本，再按日期查询，不能直接对所有点排序取末值。
        earliest: dict[Any, tuple[dt.date, dt.date, int, dict[str, float | None]]] = {}
        for i, p in enumerate(raw_pts):
            if not isinstance(p, Mapping):
                raise OracleInputError(f"fin_points[{i}] 必须是对象")
            period_raw = p.get("period")
            period = (_parse_date(period_raw, name=f"fin_points[{i}].period")
                      if period_raw is not None else None)
            vf_raw = p.get("visible_from", p.get("reportDate", p.get("report_date")))
            vf = _parse_date(vf_raw, name=f"fin_points[{i}].visible_from")
            vals = {
                m: _opt_float(p.get(fld), name=f"fin_points[{i}].{fld}")
                for m, (fld, _label) in _C6_FIELDS.items()
            }
            key: Any = period if period is not None else ("__missing_period__", i)
            cur = earliest.get(key)
            if cur is None or vf < cur[0]:
                earliest[key] = (vf, period or dt.date.min, i, vals)
        pairs: dict[str, list[tuple[dt.date, float]]] = {
            "PE": [], "PB": [], "PS": [],
        }
        for vf, _period, _i, vals in sorted(
                earliest.values(), key=lambda x: (x[1], x[2])):
            for m, val in vals.items():
                if val is not None:
                    pairs[m].append((vf, val))
        lookups = {m: _fundamental_lookup(pairs[m]) for m in _C4C5_METRICS}

    return {
        "dates": dates, "cp": cp, "r_cp": r_cp, "valuation": valuation,
        "annual_fee": annual_fee, "lookups": lookups,
    }


def _build_targets(dates: Sequence[dt.date], cp: Sequence[float | None],
                   max_quarters: int) -> list[list[tuple[int, int, int]]]:
    """每个信号日索引 i -> [(quarters, buy_idx, exit_idx)]（已过滤无未来/cp 非法）。"""
    n = len(dates)
    out: list[list[tuple[int, int, int]]] = [[] for _ in range(n)]
    for i in range(n):
        bidx = i + 1
        if bidx >= n:
            continue
        bcp = cp[bidx]
        if bcp is None or bcp <= 0:
            continue
        for q in range(1, max_quarters + 1):
            raw = _add_months(dates[bidx], 3 * q)
            eidx = bisect.bisect_left(dates, raw)
            if eidx >= n:
                continue
            ecp = cp[eidx]
            if ecp is None or ecp <= 0:
                continue
            out[i].append((q, bidx, eidx))
    return out


def _empty_test(reason: str, current_pct: float | None,
                window: list[float] | None) -> dict[str, Any]:
    return {
        "passed": False, "reason": reason, "best_pair": None, "sample_days": 0,
        "clips": 0, "years": 0, "current_pct": current_pct, "window": window,
        "flags": [], "quarters": [],
    }


def _run_low_zone_test(
    *,
    dates: Sequence[dt.date],
    cp: Sequence[float | None],
    r_cp: Sequence[float | None] | None,
    values: Sequence[float | None],
    pcts: Sequence[float | None],
    mask: Sequence[bool] | None,
    window: tuple[float, float] | None,
    current_pct: float | None,
    params: Mapping[str, Any],
    targets: Sequence[Sequence[tuple[int, int, int]]],
    fundamental_lookup,
) -> dict[str, Any]:
    n = min(len(dates), len(pcts))
    low_zone = float(params["low_zone"])
    max_q = int(params["max_quarters"])
    trade_cost = float(params["trade_cost"])
    window_out = list(window) if window is not None else None
    gated: list[float | None] = []
    for i in range(n):
        p = pcts[i]
        ok = p is not None and (mask is None or (i < len(mask) and bool(mask[i])))
        gated.append(float(p) if ok else None)
    if all(v is None for v in gated):
        # 生产 test_low_zone 的这一早退不携带 current_pct/window。
        return _empty_test("没有已进入分区的有效分位", None, None)
    pct_map = {dates[i]: gated[i] for i in range(n) if gated[i] is not None}
    if window is not None:
        sample_dates = {d for d, p in pct_map.items() if window[0] <= p <= window[1]}
    else:
        sample_dates = {d for d, p in pct_map.items() if p <= low_zone}
    if not sample_dates:
        res = _empty_test("低区样本为空", current_pct, window_out)
        res["flags"] = ["sample_empty"]
        return res

    trades: list[dict[str, Any]] = []
    for i in range(n):
        if gated[i] is None or dates[i] not in sample_dates:
            continue
        for q, bidx, eidx in targets[i]:
            buy_cp = cp[bidx]
            exit_cp = cp[eidx]
            assert buy_cp is not None and exit_cp is not None
            ret_price = math.log(exit_cp / buy_cp)
            ret_total: float | None = None
            if (r_cp is not None and r_cp[bidx] and r_cp[eidx]
                    and r_cp[bidx] > 0 and r_cp[eidx] > 0):
                ret_total = math.log(r_cp[eidx] / r_cp[bidx])
            trades.append({
                "signal": dates[i], "buy": dates[bidx], "exit": dates[eidx],
                "q": q, "bidx": bidx, "eidx": eidx,
                "ret_price": ret_price, "ret_total": ret_total,
                "buy_cp": buy_cp, "exit_cp": exit_cp,
            })
    if not trades:
        res = _empty_test("样本存在，但无足够未来数据形成持有期",
                          current_pct, window_out)
        res["flags"] = ["no_forward"]
        return res

    qs: dict[int, dict[str, Any]] = {}
    for q in range(1, max_q + 1):
        rs = [(t["exit_cp"] / t["buy_cp"] - 1.0) if t["buy_cp"] > 0 else 0.0
              for t in trades if t["q"] == q]
        st: dict[str, Any] = {key: None for key in _Q_KEYS}
        st.update({"quarter": q, "n": len(rs), "pl_inf": False,
                   "win_n": 0, "loss_n": 0, "zero_n": 0})
        if rs:
            wins = [r for r in rs if r > 0]
            losses = [r for r in rs if r < 0]
            st["win_n"] = len(wins)
            st["loss_n"] = len(losses)
            st["zero_n"] = len(rs) - len(wins) - len(losses)
            st["win_rate"] = len(wins) / len(rs)
            st["avg_ret"] = sum(rs) / len(rs)
            st["cost"] = _annual_fee(params) * (q / 4.0) + trade_cost
            p_w = len(wins) / len(rs)
            p_l = len(losses) / len(rs)
            w_mean = sum(wins) / len(wins) if wins else None
            l_mean = sum(losses) / len(losses) if losses else None
            st["ev_mean"] = sum(rs) / len(rs)
            w_med = _median(wins) if wins else None
            l_med = _median(losses) if losses else None
            if w_med is not None and l_med is not None:
                st["ev_med"] = p_w * w_med + p_l * l_med
            elif w_med is not None:
                st["ev_med"] = w_med
            elif l_med is not None:
                st["ev_med"] = l_med
            else:
                st["ev_med"] = 0.0
            st["ev_mean_net"] = st["ev_mean"] - st["cost"]
            st["ev_med_net"] = st["ev_med"] - st["cost"]
            st["true_median_net"] = _median(rs) - st["cost"]
            with_total = [t for t in trades
                          if t["q"] == q and t["ret_total"] is not None]
            totals = [math.expm1(t["ret_total"]) for t in with_total]
            st["avg_total_ret"] = (sum(totals) / len(totals)) if totals else None
            divs = [math.expm1(t["ret_total"]) - (t["exit_cp"] / t["buy_cp"] - 1.0)
                    for t in with_total]
            st["avg_div"] = (sum(divs) / len(divs)) if divs else None
            st["win_mean"], st["loss_mean"] = w_mean, l_mean
            st["win_median"], st["loss_median"] = w_med, l_med
            if w_mean is not None and l_mean is not None and l_mean != 0:
                st["plr"] = abs(w_mean / l_mean)
            elif wins and not losses:
                st["plr"] = None
                st["pl_inf"] = True
            elif not wins and losses:
                st["plr"] = 0.0
            if w_med is not None and l_med is not None and l_med != 0:
                st["plr_med"] = abs(w_med / l_med)
            elif wins and not losses:
                st["plr_med"] = None
            elif not wins and losses:
                st["plr_med"] = 0.0
        qs[q] = st

    # 归因（value_field 始终传入；带 fundamental_lookup 时 val_contrib_mean 会被 common 子集覆盖）
    for q, st in qs.items():
        vals: list[float] = []
        sum_v = 0.0
        gross = 0.0
        common_v: list[float] = []
        common_f: list[float] = []
        common_r: list[float] = []
        common_simple: list[float] = []
        residual_vals: list[float] = []
        for t in trades:
            if t["q"] != q:
                continue
            v0, v1 = values[t["bidx"]], values[t["eidx"]]
            if v0 and v1 and v0 > 0 and v1 > 0:
                v = math.log(v1 / v0)
                vals.append(v)
                if t["ret_price"] is not None and abs(t["ret_price"]) > 1e-12:
                    f = t["ret_price"] - v
                    sum_v += v
                    gross += abs(v) + abs(f)
                if fundamental_lookup is not None:
                    fv0 = fundamental_lookup(t["buy"])
                    fv1 = fundamental_lookup(t["exit"])
                    if fv0 and fv1 and fv0 > 0 and fv1 > 0:
                        factual = math.log(fv1 / fv0)
                        if t["ret_price"] is not None:
                            common_v.append(v)
                            common_f.append(factual)
                            common_r.append(t["ret_price"])
                            common_simple.append(t["exit_cp"] / t["buy_cp"] - 1.0)
                            residual_vals.append(t["ret_price"] - v - factual)
        if vals:
            st["val_contrib_mean"] = sum(vals) / len(vals)
        if gross:
            st["val_contrib_share"] = sum_v / gross
        if common_f:
            n_common = len(common_f)
            st["val_contrib_mean"] = sum(common_v) / n_common
            st["fund_contrib_mean"] = sum(common_f) / n_common
            st["price_contrib_mean"] = sum(common_r) / n_common
            st["actual_price_mean"] = sum(common_simple) / n_common
            st["residual_mean"] = sum(residual_vals) / n_common

    dates_sig = sorted({t["signal"] for t in trades})
    all_dates = dates[:n]
    pos = {d: i for i, d in enumerate(all_dates)}
    idx = sorted(pos[d] for d in dates_sig if d in pos)
    clips = 0
    if idx:
        clips = 1
        for a, b in zip(idx, idx[1:]):
            if b != a + 1:
                clips += 1
    res: dict[str, Any] = {
        "passed": False, "reason": "", "best_pair": None,
        "sample_days": len(dates_sig), "clips": clips,
        "years": len({d.year for d in dates_sig}),
        "current_pct": current_pct, "window": window_out, "flags": [],
        "quarters": [qs[q] for q in range(1, max_q + 1)],
    }
    if res["sample_days"] < 30:
        res["flags"].append("sample_negligible")
    elif res["sample_days"] < 100:
        res["flags"].append("sample_thin")
    if any(q["pl_inf"] for q in res["quarters"]):
        res["flags"].append("pl_inf")
    pair: tuple[int, int] | None = None
    for q in range(1, max_q):
        a, b = qs[q], qs[q + 1]
        if (a["ev_mean_net"] is not None and a["ev_mean_net"] > 0
                and a["ev_med_net"] is not None and a["ev_med_net"] > 0
                and b["ev_mean_net"] is not None and b["ev_mean_net"] > 0
                and b["ev_med_net"] is not None and b["ev_med_net"] > 0):
            pair = (q, q + 1)
            break
    if pair is None:
        res["reason"] = (
            "N=1..8 中无连续 2 季同时满足 净期望(均值)>0 且 净期望(中位)>0")
        return res
    res["passed"] = True
    res["best_pair"] = [pair[0], pair[1]]
    res["reason"] = f"N={pair[0]}~{pair[1]} 达标"
    return res


def _annual_fee(params: Mapping[str, Any]) -> float:
    return float(params["annual_fee"])


def _a_speed_from_c4(low_metrics: Sequence[str],
                     c4: Mapping[str, Any]) -> float:
    """A = (每季净期望均值按 N 折季的平均 + 样本真实中位净收益按 N 折季的平均)/2。"""
    cmean_vals: list[float] = []
    tmed_vals: list[float] = []
    for m in low_metrics:
        c = c4.get(m) or {}
        qs = {q.get("quarter"): q for q in (c.get("quarters") or [])
              if isinstance(q, Mapping)}
        for n in (c.get("best_pair") or []):
            q = qs.get(n)
            if not isinstance(q, Mapping):
                continue
            for key, out in (("ev_mean_net", cmean_vals),
                             ("true_median_net", tmed_vals)):
                ev = q.get(key)
                if ev is None:
                    continue
                base = 1.0 + float(ev)
                if base > 0:
                    out.append(base ** (1.0 / n) - 1.0)
    cmean = sum(cmean_vals) / len(cmean_vals) if cmean_vals else 0.0
    tmed = sum(tmed_vals) / len(tmed_vals) if tmed_vals else 0.0
    return (cmean + tmed) / 2.0


def recompute_returns_index(
    entry: Mapping[str, Any],
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """独立重算单个指数的低区统计（C4/C5）、low_metrics 与 a_speed。

    返回 ``{"current_pcts", "low_metrics", "c4", "c5", "a_speed"}``：
    c5 三个指标都有；c4 非当前低区指标为 None。
    """
    p = _normalize_params(params)
    parsed = _parse_return_entry(entry)
    p["annual_fee"] = parsed["annual_fee"]
    dates = parsed["dates"]
    cp = parsed["cp"]
    r_cp = parsed["r_cp"]
    lookups = parsed["lookups"]
    targets = _build_targets(dates, cp, int(p["max_quarters"]))
    pcts: dict[str, list[float | None]] = {}
    masks: dict[str, list[bool]] = {}
    for m in _C4C5_METRICS:
        pcts[m] = expanding_percentiles_missing(
            parsed["valuation"][m], warmup=int(p["warmup"]))
        masks[m] = zone_gate_mask(
            pcts[m], warmup=int(p["warmup"]),
            low=float(p["zone_gate_low"]), high=float(p["zone_gate_high"]))
    current = {m: (pcts[m][-1] if pcts[m] else None) for m in _C4C5_METRICS}
    low_metrics = [m for m in _C4C5_METRICS
                   if current.get(m) is not None
                   and current[m] <= float(p["low_zone"])]
    c5: dict[str, Any] = {}
    c4: dict[str, Any] = {}
    width = float(p["current_window"])
    low_zone = float(p["low_zone"])
    for m in _C4C5_METRICS:
        lookup = lookups.get(m) if lookups is not None else None
        c5[m] = _run_low_zone_test(
            dates=dates, cp=cp, r_cp=r_cp, values=parsed["valuation"][m],
            pcts=pcts[m], mask=masks[m], window=None, current_pct=None,
            params=p, targets=targets, fundamental_lookup=lookup)
        if m in low_metrics:
            cur = current[m]
            assert cur is not None
            win = (max(0.0, cur - width), min(low_zone, cur + width))
            res4 = _run_low_zone_test(
                dates=dates, cp=cp, r_cp=r_cp, values=parsed["valuation"][m],
                pcts=pcts[m], mask=masks[m], window=win, current_pct=cur,
                params=p, targets=targets, fundamental_lookup=lookup)
            if cur - width < 0:
                res4["flags"].append("window_left_truncated")
            if cur + width > low_zone:
                res4["flags"].append("window_right_truncated")
            c4[m] = res4
        else:
            c4[m] = None
    return {
        "current_pcts": current,
        "low_metrics": low_metrics,
        "c4": c4,
        "c5": c5,
        "a_speed": _a_speed_from_c4(low_metrics, c4),
    }


# ================================================================ C6 财务
def _parse_fin_point_raw(point: Mapping[str, Any], idx: int) -> dict[str, Any] | None:
    """解析 fin_points 的一个点（已是 normalize_fin 形状）。全空字段点被丢弃。"""
    if not isinstance(point, Mapping):
        raise OracleInputError(f"fin_points[{idx}] 必须是对象")
    period = _parse_date(point.get("period"), name=f"fin_points[{idx}].period")
    rd_raw = point.get("reportDate", point.get("report_date"))
    vf_raw = point.get("visible_from")
    rd = _try_date(rd_raw) if rd_raw is not None else None
    vf = _try_date(vf_raw) if vf_raw is not None else None
    if vf is None:
        vf = rd
    if rd is None:
        rd = vf
    if vf is None:
        raise OracleInputError(
            f"fin_points[{idx}] 缺少 visible_from / reportDate")
    if rd is not None and rd != vf:
        raise OracleInputError(
            f"fin_points[{idx}] visible_from={vf} != reportDate={rd}（PIT 口径不一致）")
    vals = {
        fld: _opt_float(point.get(fld), name=f"fin_points[{idx}].{fld}")
        for fld in ("np_ttm", "equity", "revenue_ttm")
    }
    if all(v is None for v in vals.values()):
        return None
    return {
        "period": period, "visible_from": vf, "report_date": rd,
        "report_type": str(point.get("report_type")
                           or point.get("reportType") or ""),
        "np_ttm": vals["np_ttm"], "equity": vals["equity"],
        "revenue_ttm": vals["revenue_ttm"],
    }


def _parse_fin_points(points: Any) -> list[dict[str, Any]]:
    if not isinstance(points, Sequence) or isinstance(points, (str, bytes)):
        raise OracleInputError("fin_points 必须是列表")
    out: list[dict[str, Any]] = []
    for i, p in enumerate(points):
        parsed = _parse_fin_point_raw(p, i)
        if parsed is not None:
            out.append(parsed)
    return out


def _eligible_by_period(fin: Sequence[Mapping[str, Any]], as_of: dt.date) -> list[dict[str, Any]]:
    by: dict[dt.date, dict[str, Any]] = {}
    for p in fin:
        vf = p["visible_from"]
        period = p["period"]
        if vf is None or period is None or vf > as_of:
            continue
        cur = by.get(period)
        if cur is None or vf < cur["visible_from"]:
            by[period] = p
    return [by[k] for k in sorted(by)]


def _detect_financial_anomalies(
    eligible: Sequence[Mapping[str, Any]],
) -> dict[dt.date, str]:
    """相邻实际期间营收TTM、净资产、净利润TTM同时 >50% 下滑；自首次异常期向后传播。"""
    actual = sorted(eligible, key=lambda p: p["period"])
    flagged: dict[dt.date, str] = {}
    for prev, cur in zip(actual, actual[1:]):
        vals = [
            (prev["revenue_ttm"], cur["revenue_ttm"]),
            (prev["equity"], cur["equity"]),
            (prev["np_ttm"], cur["np_ttm"]),
        ]
        if all(a is not None and b is not None and a > 0 and b > 0
               and (b / a) < 0.5 for a, b in vals):
            if not flagged:
                flagged[cur["period"]] = ANOMALY_REASON
    if flagged:
        first = min(flagged)
        for p in actual:
            if p["period"] >= first:
                flagged[p["period"]] = ANOMALY_REASON
    return flagged


def _candidate_row(row: Any, *, area: str = "cn") -> dict[str, Any] | None:
    """把缺口观测返回的候选行（原始 q.* 行或已归一化点）按 area 解析成统一形状。"""
    if not isinstance(row, Mapping):
        return None
    if isinstance(row.get("q"), Mapping):
        q = row["q"]
        paths = {
            metric: financial_fields.paths_for(area, metric)
            for metric in financial_fields.METRICS
        }

        def fin(metric: str) -> float | None:
            for path in paths[metric]:
                value = _raw_num(_dig(q, path[2:] if path.startswith("q.") else path))
                if value is not None:
                    return value
            return None

        np_ttm = fin("PE")
        equity = fin("PB")
        revenue = fin("PS")
        period_raw = next((row.get(k) for k in ("standardDate", "date", "period")
                           if row.get(k)), None)
        report_raw = row.get("reportDate", row.get("report_date"))
        report_type = str(row.get("reportType") or row.get("report_type") or "")
    else:
        np_ttm = _raw_num(row.get("np_ttm"))
        equity = _raw_num(row.get("equity"))
        revenue = _raw_num(row.get("revenue_ttm"))
        period_raw = next((row.get(k) for k in ("standardDate", "date", "period")
                           if row.get(k)), None)
        report_raw = row.get("reportDate", row.get("report_date"))
        report_type = str(row.get("reportType") or row.get("report_type") or "")
    period = _try_date(period_raw)
    rd = _try_date(report_raw)
    return {
        "raw": row,
        "period": period,
        "period_iso": period.isoformat() if period else "",
        "reportDateRaw": str(report_raw) if report_raw is not None else "",
        "report_date": rd,
        "report_date_iso": rd.isoformat() if rd else "",
        "report_type": report_type,
        "np_ttm": np_ttm, "equity": equity, "revenue_ttm": revenue,
    }


def _usable_candidate(
    cand: Mapping[str, Any], period: dt.date, asof: dt.date | None
) -> tuple[dict[str, Any] | None, str]:
    if cand["period"] != period:
        return None, "报告期不匹配"
    rt = str(cand["report_type"] or "")
    allowed = {
        3: {"first_quarterly_report", "first_quarter_report", "quarterly_report"},
        6: {"interim_report", "semiannual_report", "quarterly_report"},
        9: {"third_quarterly_report", "third_quarter_report", "quarterly_report"},
        12: {"annual_report", "quarterly_report"},
    }.get(period.month, set())
    if allowed and rt not in allowed:
        return None, f"报告类型不匹配:{rt or '缺失'}"
    rd = cand["report_date"]
    if rd is None or rd.year < 1990 or (asof is not None and rd > asof):
        return None, "reportDate非法或晚于数据截止日"
    if (cand["np_ttm"] is None and cand["equity"] is None
            and cand["revenue_ttm"] is None):
        return None, "理杏仁有记录但所需财务字段缺失/不可用"
    return dict(cand), ""


def _derive_gap_result(
    iso: str,
    obs: Mapping[str, Any],
    *,
    code: str,
    area: str,
    subtype: str,
    metrics: Sequence[str],
    asof_iso: str | None,
    url: str,
) -> dict[str, Any]:
    """从一条缺口观测独立推导 C/E/H/D/B 状态与 evidence_id。"""
    if not isinstance(obs, Mapping):
        raise OracleInputError(f"gap_observations[{iso}] 必须是对象")
    period = _parse_date(iso, name=f"gap_observations key {iso!r}")
    core = period.month in (6, 12)
    outcome = obs.get("outcome")
    raw_sha = str(obs.get("raw_sha256") or "")
    raw_response = obs.get("raw_response")
    if raw_response is not None and raw_sha:
        try:
            got_sha = hashlib.sha256(json.dumps(
                raw_response, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        except (TypeError, ValueError) as exc:
            raise OracleInputError(
                f"gap_observations[{iso}].raw_response 不可规范化：{exc}") from exc
        if got_sha != raw_sha:
            raise OracleInputError(
                f"gap_observations[{iso}].raw_sha256 与 raw_response 重算不一致")
    res: dict[str, Any] = {
        "period": iso, "state": "", "detail": "", "usable_rows": [],
        "report_type": "", "report_date": "",
    }
    add_tail = False
    if outcome == "empty":
        if isinstance(raw_response, Mapping):
            data = raw_response.get("data") or []
            if isinstance(data, dict):
                data = [data]
            if data:
                raise OracleInputError(
                    f"gap_observations[{iso}].outcome=empty 但 raw_response.data 非空")
        res["state"] = "H" if core else "E"
        res["detail"] = ("核心定期报告期不可得（理杏仁季度查询无记录）" if core
                         else "理杏仁该季度查询无记录")
        add_tail = True
        res["raw_sha256"] = raw_sha
        res["raw_rows"] = int(obs.get("raw_rows") or 0)
    elif outcome == "no_data":
        res["state"] = "H" if core else "E"
        res["detail"] = ("核心定期报告期不可得（理杏仁无数据）" if core
                         else "理杏仁该季度查询无数据")
        add_tail = True
    elif outcome == "error":
        res["state"] = "D"
        res["detail"] = str(obs.get("error_detail") or obs.get("detail") or "")
        raw_sha = ""
    elif outcome == "rows":
        rows = obs.get("rows")
        if rows is None:
            raise OracleUnsupported(
                f"缺口 {iso} 的 rows 观测未冻结原始候选行，无法独立复算 B/C/H/D",
                fields=("gap_observations.rows",),
            )
        if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
            raise OracleInputError(f"gap_observations[{iso}].rows 必须是列表")
        if isinstance(raw_response, Mapping):
            data = raw_response.get("data") or []
            if isinstance(data, dict):
                data = [data]
            if not isinstance(data, Sequence) or isinstance(data, (str, bytes)):
                raise OracleInputError(
                    f"gap_observations[{iso}].raw_response.data 必须是列表")
            if list(rows) != list(data):
                raise OracleInputError(
                    f"gap_observations[{iso}].rows 与 raw_response.data 不一致")
        candidates = [c for c in (_candidate_row(r, area=area) for r in rows)
                      if c is not None]
        hits = [c for c in candidates if c["period"] == period]
        res["raw_sha256"] = raw_sha
        res["raw_rows"] = len(rows)
        add_tail = True
        if not hits:
            res["state"] = "H" if core else "E"
            res["detail"] = ("核心定期报告期不可得（理杏仁季度查询无记录）" if core
                             else "理杏仁该季度查询无记录")
        else:
            cands = []
            for c in hits:
                pt, why = _usable_candidate(c, period, _try_date(asof_iso))
                cands.append((c, pt, why))
            usable = [(c, pt) for c, pt, _why in cands if pt is not None]
            if usable:
                chosen, _pt = min(usable, key=lambda cp: cp[0]["reportDateRaw"])
                empties = [c for c, pt, why in cands
                           if pt is None and "字段" in why]
                if (empties and min(empties, key=lambda c: c["reportDateRaw"])
                        ["reportDateRaw"] < chosen["reportDateRaw"]):
                    res["state"] = "C"
                    res["detail"] = "理杏仁有记录但存在更早空壳/仅后续重述版，不可用于回填"
                else:
                    res["state"] = "B"
                    res["detail"] = "有效定期报告原版"
                    res["usable_rows"] = [chosen["raw"]]
                    res["report_type"] = str(chosen["report_type"] or "")
                    res["report_date"] = str(chosen["report_date_iso"] or "")
            else:
                res["state"] = "C"
                res["detail"] = cands[0][2] or "理杏仁有记录但所需财务字段缺失/不可用"
    elif outcome == "reported_state":
        raise OracleUnsupported(
            f"缺口 {iso} 只有已分类 state={obs.get('reported_state') or obs.get('state')!r}，"
            "未冻结原始行/空/失败回执，无法独立复算状态",
            fields=("gap_observations.rows",),
        )
    else:
        raise OracleInputError(
            f"gap_observations[{iso}].outcome 非法：{outcome!r}")
    if add_tail:
        res["url"] = url
        res["fs_table_type"] = subtype
    key = (code, area, subtype, iso, tuple(metrics), asof_iso)
    res["evidence_id"] = hashlib.sha256(
        f"{key}|{res['state']}|{raw_sha}".encode()).hexdigest()[:16]
    return res


def recompute_c6_index(entry: Mapping[str, Any]) -> dict[str, Any]:
    """独立重算一个指数的 C6 输出（与 results.json 的 row.c6 逐字段对齐）。"""
    if not isinstance(entry, Mapping):
        raise OracleInputError("c6 index entry 必须是 Mapping")
    for k in ("area", "code", "as_of", "low_metrics", "fin_points"):
        if k not in entry:
            raise OracleInputError(f"c6 entry 缺少 {k}")
    area = str(entry["area"])
    code = str(entry["code"])
    as_of = _parse_date(entry["as_of"], name="c6.as_of")
    low_metrics = entry["low_metrics"]
    if (not isinstance(low_metrics, Sequence) or isinstance(low_metrics, (str, bytes))
            or any(m not in _C6_FIELDS for m in low_metrics)):
        raise OracleInputError("c6.low_metrics 必须是 PE/PB/PS 子集列表")
    low_metrics = list(low_metrics)
    fin = _parse_fin_points(entry["fin_points"])

    observations_present = "gap_observations" in entry and entry["gap_observations"] is not None
    observations: Mapping[str, Any] | None = None
    gap_results: dict[str, dict[str, Any]] | None = None
    subtype = ""
    metrics: list[str] = list(gap_query_metrics(area))
    url = ""
    req = entry.get("gap_request")
    if req is not None:
        if not isinstance(req, Mapping):
            raise OracleInputError("c6.gap_request 必须是对象")
        subtype = str(req.get("fs_table_type") or "")
        if req.get("metrics") is not None:
            mm = req.get("metrics")
            if not isinstance(mm, Sequence) or isinstance(mm, (str, bytes)):
                raise OracleInputError("c6.gap_request.metrics 必须是列表")
            metrics = [str(x) for x in mm]
        url = str(req.get("url") or "")
    if observations_present:
        raw_obs = entry["gap_observations"]
        if not isinstance(raw_obs, Mapping):
            raise OracleInputError("c6.gap_observations 必须是对象")
        observations = raw_obs
        if observations and req is None:
            raise OracleInputError("有 gap_observations 时必须提供 gap_request（含 metrics 与 fs_table_type）")
        gap_results = {}
        asof_iso = as_of.isoformat()
        for iso, obs in observations.items():
            gap_results[str(iso)] = _derive_gap_result(
                str(iso), obs, code=code, area=area, subtype=subtype,
                metrics=metrics, asof_iso=asof_iso, url=url)
        # v465：production 的 resolve_financial_gaps 会用独立判为 B 的原始候选行
        # 回填 fin_points（cache/fs 不含这些定向查询行）。oracle 也只用自己从冻结
        # 原始行重分类得到的 B 结果回填，再继续做 C6 复算；C/H/E/D 不回填。
        if gap_results:
            initial = _eligible_by_period(fin, as_of)
            missing_initial: set[str] = set()
            for a_pt, b_pt in zip(initial, initial[1:]):
                missing_initial.update(
                    d.isoformat() for d in _missing_quarter_ends(a_pt["period"], b_pt["period"]))
            for missing_iso in sorted(missing_initial):
                gres = gap_results.get(missing_iso) or {}
                if gres.get("state") != "B":
                    continue
                for raw_row in gres.get("usable_rows") or []:
                    cand = _candidate_row(raw_row, area=area)
                    if (cand is None or cand["period"] is None
                            or cand["report_date"] is None
                            or cand["report_date"] > as_of):
                        continue
                    if (cand["np_ttm"] is None and cand["equity"] is None
                            and cand["revenue_ttm"] is None):
                        continue
                    fin.append({
                        "period": cand["period"],
                        "visible_from": cand["report_date"],
                        "report_date": cand["report_date"],
                        "report_type": str(cand["report_type"] or ""),
                        "np_ttm": cand["np_ttm"],
                        "equity": cand["equity"],
                        "revenue_ttm": cand["revenue_ttm"],
                    })

    daily: list[dict[str, Any]] = []
    if "daily" in entry and entry.get("daily") is not None:
        raw_daily = entry["daily"]
        if not isinstance(raw_daily, Sequence) or isinstance(raw_daily, (str, bytes)):
            raise OracleInputError("c6.daily 必须是列表")
        for i, d in enumerate(raw_daily):
            if not isinstance(d, Mapping):
                raise OracleInputError(f"c6.daily[{i}] 必须是对象")
            dd = _parse_date(d.get("date"), name=f"c6.daily[{i}].date")
            daily.append({
                "date": dd,
                "mc": _opt_float(d.get("mc"), name=f"c6.daily[{i}].mc"),
                "pb": _opt_float(d.get("pb"), name=f"c6.daily[{i}].pb"),
            })

    def oi(*, g_anomaly=False, insufficient=False, gap=1, states=(),
           decline=False, missing=False, pending=False,
           missing_equity=False) -> dict[str, Any]:
        out = {
            "g_anomaly": bool(g_anomaly),
            "insufficient_periods": bool(insufficient),
            "gap_pending": bool(pending),
            "period_gap": max(1, int(gap)),
            "gap_states": [str(x) for x in states],
            "confirmed_decline": bool(decline),
            "missing_fields": bool(missing),
        }
        if missing_equity:
            out["missing_parent_equity"] = True
        return out

    def decide(oi_dict: Mapping[str, Any]):
        state = CO.C5State(
            g_anomaly=bool(oi_dict["g_anomaly"]),
            insufficient_periods=bool(oi_dict["insufficient_periods"]),
            gap_pending=bool(oi_dict.get("gap_pending", False)),
            quarter_gap=int(oi_dict["period_gap"]),
            gap_states=tuple(oi_dict["gap_states"]),
            confirmed_decline=bool(oi_dict["confirmed_decline"]),
            missing_fields=bool(oi_dict["missing_fields"]),
            missing_parent_equity=bool(oi_dict.get("missing_parent_equity", False)),
        )
        return CO.evaluate_c5(state)

    def attach(out: dict[str, Any], oi_dict: dict[str, Any]) -> dict[str, Any]:
        exp = decide(oi_dict)
        out["oracle_inputs"] = oi_dict
        out["oracle_expected"] = {"status": exp.status, "reason": exp.reason}
        return out

    eligible = _eligible_by_period(fin, as_of)
    if len(eligible) < 2:
        oi_dict = oi(insufficient=True)
        exp = decide(oi_dict)
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": "财务数据不足（按可见日截断）", "metrics": low_metrics,
            "parts": {}, "streaks": {},
        }, oi_dict)
    latest, prev = eligible[-1], eligible[-2]
    lp, pp = latest["period"], prev["period"]
    if area in ("cn", "hk") and "PB" in low_metrics and (
            prev.get("equity") is None or latest.get("equity") is None):
        _gap_early = _quarter_index(lp) - _quarter_index(pp)
        _missing_early = [d.isoformat() for d in _missing_quarter_ends(pp, lp)]
        _states_early = [str(((gap_results or {}).get(p) or {}).get("state") or "D") for p in _missing_early]
        oi_dict = oi(gap=_gap_early, states=_states_early, missing=True, missing_equity=True)
        exp = decide(oi_dict)
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": CO.C5_REASON_MISSING_PARENT_EQUITY
                      + "：条件5不计算、不比较、不通过",
            "metrics": low_metrics,
            "parts": {"PB": CO.C5_REASON_MISSING_PARENT_EQUITY},
            "streaks": {"PB": 0}, "periods": [str(pp), str(lp)], "marker": "",
            "interval_quarters": _gap_early, "missing_quarters": _missing_early,
            "gap_states": _states_early,
            "metric_pairs": {"PB": {"prev": prev.get("equity"), "current": latest.get("equity")}},
        }, oi_dict)
    gap_all = _quarter_index(lp) - _quarter_index(pp)
    missing_all = [d.isoformat() for d in _missing_quarter_ends(pp, lp)]
    states_all = [str(((gap_results or {}).get(p) or {}).get("state") or "D")
                  for p in missing_all]
    anomalies = _detect_financial_anomalies(eligible)
    if lp in anomalies or pp in anomalies:
        oi_dict = oi(g_anomaly=True, gap=gap_all, states=states_all)
        exp = decide(oi_dict)
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": (
                f"{DATA_ANOMALY_LABEL}：{anomalies.get(lp) or anomalies.get(pp)}；"
                f"相关报告期 {pp}→{lp} 不计算下降结论，先向理杏仁/指数公司核实"),
            "metrics": low_metrics, "parts": {}, "streaks": {},
            "periods": [str(pp), str(lp)], "interval_quarters": gap_all,
            "missing_quarters": missing_all, "gap_states": states_all,
            "anomaly_periods": [str(x) for x in (lp, pp) if x in anomalies],
            "marker": "",
        }, oi_dict)

    periods = [str(pp), str(lp)]
    gap = gap_all
    missing = missing_all
    base_out: dict[str, Any] = {
        "metrics": low_metrics, "periods": periods,
        "interval_quarters": gap, "missing_quarters": missing, "marker": "",
    }
    if missing:
        base_out["gap_states"] = states_all
        if gap > 4:
            oi_dict = oi(gap=gap, states=states_all)
            exp = decide(oi_dict)
            return attach({
                "passed": False, "status": exp.status, "reason": exp.reason,
                "detail": (
                    f"最新实际报告期 {lp} 与上一实际报告期 {pp} 间隔 {gap} "
                    "个季度，超过12个月不可比"),
                **base_out,
            }, oi_dict)
        if gap_results is None:
            states_d = ["D"] * len(missing)
            oi_dict = oi(gap=gap, states=states_d, pending=True)
            exp = decide(oi_dict)
            return attach({
                "passed": False, "status": exp.status, "reason": exp.reason,
                "detail": (
                    f"最新实际报告期 {lp} 与上一实际报告期 {pp} 之间缺季度 "
                    f"{','.join(missing)}；未完成理杏仁定向核查"),
                **base_out,
            }, oi_dict)
        resmap = gap_results
        states = [str((resmap.get(p) or {}).get("state") or "D") for p in missing]
        base_out["gap_states"] = states
        if any(s == "H" for s in states):
            oi_dict = oi(gap=gap, states=states)
            exp = decide(oi_dict)
            return attach({
                "passed": False, "status": exp.status, "reason": exp.reason,
                "detail": (
                    "半年报/年报等核心报告期缺失（理杏仁数据源层），不得跨期替代："
                    + ",".join(missing)),
                "gap_states": states, **base_out,
            }, oi_dict)
        if any(s not in ("C", "E") for s in states):
            oi_dict = oi(gap=gap, states=states)
            exp = decide(oi_dict)
            return attach({
                "passed": False, "status": exp.status, "reason": exp.reason,
                "detail": (
                    f"缺季度 {','.join(missing)} 定向核查未确认；"
                    "不得标未披露或跨期计算"),
                "gap_states": states, **base_out,
            }, oi_dict)
        gap_c = any(s == "C" for s in states)
        if gap_c:
            verification = {"verified": [], "results": resmap}
        else:
            verified = set(missing)
            verification = {"verified": sorted(verified), "results": resmap}
        if not gap_c:
            base_out["marker"] = GAP_MARKER
            base_out["gap_states"] = [
                ("E" if p in verified else "D") for p in missing]
        base_out["verification"] = verification

    def value_of(point: Mapping[str, Any], fld: str) -> float | None:
        return point[fld]

    def fin_streak(fld: str) -> int:
        vals = [(p["period"], value_of(p, fld)) for p in eligible]
        vals = [(p, v) for p, v in vals if v is not None]
        if len(vals) < 2:
            return 0
        count = 0
        j = len(vals) - 1
        while j > 0:
            if _quarter_index(vals[j][0]) - _quarter_index(vals[j - 1][0]) != 1:
                break
            if vals[j][1] <= vals[j - 1][1]:
                break
            count += 1
            j -= 1
        return count

    parts: dict[str, str] = {}
    streaks: dict[str, int] = {}
    bad: list[str] = []
    missing_fields: list[str] = []
    metric_pairs: dict[str, dict[str, float | None]] = {}
    for m in low_metrics:
        fld, label = _C6_FIELDS[m]
        a = value_of(prev, fld)
        b = value_of(latest, fld)
        if a is None or b is None:
            metric_pairs[m] = {
                "prev": None if a is None else float(a),
                "current": None if b is None else float(b),
            }
            missing_fields.append(m)
            parts[m] = f"{label}：缺数据"
            streaks[m] = 0
            continue
        metric_pairs[m] = {"prev": float(a), "current": float(b)}
        streaks[m] = fin_streak(fld) if not missing else 0
        chg = (b - a) / abs(a) * 100.0 if a != 0 else None
        if b <= a:
            bad.append(m)
            parts[m] = (f"{label}：{chg:+.2f}%" if chg is not None
                        else f"{label}：未上升")
        else:
            parts[m] = (f"{label}：{chg:+.2f}%" if chg is not None
                        else f"{label}：上升（上期为0，%不适用）")
    if base_out["marker"]:
        detail = (
            f"{base_out['marker']}（最新报告期 {lp}；上一实际报告期 {pp}；"
            f"间隔 {gap} 个季度；缺失季度：{'、'.join(missing)}）："
            + "；".join(parts[m] for m in parts))
    else:
        detail = "；".join(
            f"{parts[m]}（连涨{streaks.get(m, 0)}季）" for m in parts)
    states_final = list(base_out.get("gap_states") or []) if missing else []
    base_out["metric_pairs"] = metric_pairs
    oi_dict = oi(gap=gap, states=states_final, decline=bool(bad),
                 missing=bool(missing_fields))
    exp = decide(oi_dict)
    if exp.status == CO.STATUS_REJECTED:
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": detail, "parts": parts, "streaks": streaks, **base_out,
        }, oi_dict)
    if exp.reason == CO.C5_REASON_RECORD_UNUSABLE:
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": (
                "理杏仁有报告期记录但所需财务字段缺失/不可用（非未披露），"
                "不计算跨期：" + ",".join(missing)),
            "parts": parts, "streaks": streaks, **base_out,
        }, oi_dict)
    if exp.reason in (CO.C5_REASON_FIELD_MISSING, CO.C5_REASON_MISSING_PARENT_EQUITY):
        return attach({
            "passed": False, "status": exp.status, "reason": exp.reason,
            "detail": detail, "parts": parts, "streaks": streaks, **base_out,
        }, oi_dict)
    if exp.status == CO.STATUS_PASS:
        return attach({
            "passed": True, "status": exp.status, "reason": exp.reason,
            "detail": detail, "parts": parts, "streaks": streaks, **base_out,
        }, oi_dict)
    return attach({
        "passed": False, "status": "unjudged", "reason": "oracle状态不一致",
        "detail": f"生产={exp.status}/{exp.reason} 与冻结真值表不一致",
        "parts": parts, "streaks": streaks, **base_out,
    }, oi_dict)


# ================================================================ 比较
def _compare_values(
    prod: Any,
    oracle: Any,
    path: str,
    bad: list[str],
    *,
    abs_tol: float = ABS_TOL,
    rel_tol: float = REL_TOL,
    skip_fields: frozenset[str] = frozenset(),
) -> list[str]:
    if isinstance(prod, Mapping) and isinstance(oracle, Mapping):
        for key in sorted(set(prod) | set(oracle)):
            if key in skip_fields:
                continue
            if key not in prod:
                bad.append(f"{path}.{key}: 生产缺少该字段")
                continue
            if key not in oracle:
                bad.append(f"{path}.{key}: 生产多余该字段")
                continue
            _compare_values(prod[key], oracle[key], f"{path}.{key}", bad,
                            abs_tol=abs_tol, rel_tol=rel_tol,
                            skip_fields=skip_fields)
        return bad
    if isinstance(prod, (list, tuple)) and isinstance(oracle, (list, tuple)):
        if len(prod) != len(oracle):
            bad.append(f"{path}: 长度 生产={len(prod)} oracle={len(oracle)}")
            return bad
        for i, (a, b) in enumerate(zip(prod, oracle)):
            _compare_values(a, b, f"{path}[{i}]", bad,
                            abs_tol=abs_tol, rel_tol=rel_tol,
                            skip_fields=skip_fields)
        return bad
    if isinstance(prod, bool) or isinstance(oracle, bool):
        if prod is not oracle:
            bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
        return bad
    if prod is None or oracle is None or isinstance(prod, str) or isinstance(oracle, str):
        if prod != oracle:
            bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
        return bad
    if isinstance(prod, int) and isinstance(oracle, int):
        if prod != oracle:
            bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
        return bad
    try:
        fa, fb = float(prod), float(oracle)
    except (TypeError, ValueError):
        if prod != oracle:
            bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
        return bad
    if not (math.isfinite(fa) and math.isfinite(fb)):
        if not (math.isnan(fa) and math.isnan(fb)) and fa != fb:
            bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
        return bad
    if not math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol):
        bad.append(f"{path}: 生产={prod!r} oracle={oracle!r}")
    return bad


def compare_return_index(
    row: Mapping[str, Any],
    expected: Mapping[str, Any],
    *,
    abs_tol: float = ABS_TOL,
    rel_tol: float = REL_TOL,
    skip_fields: Iterable[str] = (),
) -> list[str]:
    """比较 row.c4 / row.c5 与 ``recompute_returns_index`` 的结果。"""
    bad: list[str] = []
    skip = frozenset(skip_fields)
    _compare_values(row.get("c4") or {}, expected.get("c4") or {}, "c4", bad,
                    abs_tol=abs_tol, rel_tol=rel_tol, skip_fields=skip)
    _compare_values(row.get("c5") or {}, expected.get("c5") or {}, "c5", bad,
                    abs_tol=abs_tol, rel_tol=rel_tol, skip_fields=skip)
    return bad


def _mask_b_usable_rows(payload: Mapping[str, Any]) -> dict[str, Any]:
    """B 状态验证结果里的 usable_rows 是原始 API 行；对外只比较「非空且等数」。"""
    out = json.loads(json.dumps(payload))
    ver = out.get("verification")
    if isinstance(ver, dict):
        results = ver.get("results")
        if isinstance(results, dict):
            for res in results.values():
                if isinstance(res, dict) and res.get("state") == "B":
                    rows = res.get("usable_rows")
                    if isinstance(rows, list):
                        res["usable_rows"] = ["<frozen-raw-row>"] * len(rows)
    return out


def compare_c6_index(
    row: Mapping[str, Any],
    expected: Mapping[str, Any],
    *,
    abs_tol: float = ABS_TOL,
    rel_tol: float = REL_TOL,
) -> list[str]:
    """比较 row.c6（以及可选的 row.c6_metrics）与 ``recompute_c6_index`` 的结果。"""
    bad: list[str] = []
    prod = row.get("c6") if isinstance(row, Mapping) else None
    if not isinstance(prod, Mapping):
        return ["c6: 生产缺少 c6 对象"]
    p = _mask_b_usable_rows(prod)
    e = _mask_b_usable_rows(expected)
    # v470: production verification gap rows may carry the frozen raw_response
    # input added for the single-index B-gap oracle; it is an input envelope,
    # not a production verdict field. Independent c6 validation checks it in
    # c6_oracle_inputs; comparison ignores this extra field only.
    _compare_values(p, e, "c6", bad, abs_tol=abs_tol, rel_tol=rel_tol,
                    skip_fields=frozenset({"raw_response"}))
    if "c6_metrics" in row:
        got = row.get("c6_metrics")
        want = expected.get("metrics")
        if list(got or []) != list(want or []):
            bad.append(f"c6_metrics: 生产={got!r} oracle={want!r}")
    return bad


def _quarter_field_nonnull(payload: Any, field: str) -> bool:
    if not isinstance(payload, Mapping):
        return False
    for m in _C4C5_METRICS:
        res = payload.get(m)
        if not isinstance(res, Mapping):
            continue
        for q in res.get("quarters") or []:
            if isinstance(q, Mapping) and q.get(field) is not None:
                return True
    return False


# ================================================================ 输出聚合
def _split_inputs(inputs: Any) -> tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]:
    if inputs is None:
        return None, None
    if not isinstance(inputs, Mapping):
        raise TypeError("inputs 必须是 Mapping")
    ret = inputs.get("return_oracle_inputs")
    if ret is None:
        ret = inputs.get("returns")
    if ret is None:
        ret = inputs.get("return")
    if ret is None and inputs.get("schema") == RETURN_INPUT_SCHEMA:
        ret = inputs
    c6 = inputs.get("c6_oracle_inputs")
    if c6 is None:
        c6 = inputs.get("c6")
    if c6 is None and inputs.get("schema") == C6_INPUT_SCHEMA:
        c6 = inputs
    return (ret if isinstance(ret, Mapping) else None,
            c6 if isinstance(c6, Mapping) else None)


def evaluate_returns_fin_oracles(
    results: Any,
    inputs: Any,
    *,
    abs_tol: float = ABS_TOL,
    rel_tol: float = REL_TOL,
) -> dict[str, Any]:
    """聚合独立复核：返回 checks / coverage / unsupported。"""
    if isinstance(results, Mapping):
        rows = list(results.get("rows") or [])
        results_params = results.get("params") if isinstance(results.get("params"), Mapping) else None
    else:
        rows = list(results or [])
        results_params = None
    ret_inputs, c6_inputs = _split_inputs(inputs)
    ret_indices: Mapping[str, Any] = {}
    ret_params = _normalize_params(None)
    if ret_inputs is not None:
        if ret_inputs.get("schema") not in (None, RETURN_INPUT_SCHEMA):
            raise OracleInputError(f"return_oracle_inputs schema 非法：{ret_inputs.get('schema')!r}")
        raw_indices = ret_inputs.get("indices")
        if not isinstance(raw_indices, Mapping):
            raise OracleInputError("return_oracle_inputs.indices 必须是对象")
        ret_indices = raw_indices
        ret_params = _normalize_params(ret_inputs.get("params"))
    c6_indices: Mapping[str, Any] = {}
    if c6_inputs is not None:
        if c6_inputs.get("schema") not in (None, C6_INPUT_SCHEMA):
            raise OracleInputError(f"c6_oracle_inputs schema 非法：{c6_inputs.get('schema')!r}")
        raw_indices = c6_inputs.get("indices")
        if not isinstance(raw_indices, Mapping):
            raise OracleInputError("c6_oracle_inputs.indices 必须是对象")
        c6_indices = raw_indices

    unsupported: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []

    # ---------- params 对照
    param_bad: list[str] = []
    if results_params is not None:
        for key in DEFAULT_RETURN_PARAMS:
            if key not in results_params:
                continue
            want = ret_params[key]
            got = results_params[key]
            if key in ("warmup", "max_quarters", "min_low_metrics"):
                if isinstance(got, bool) or not isinstance(got, (int, float)) or float(got) != float(want):
                    param_bad.append(f"params.{key}: results={got!r} oracle={want!r}")
            else:
                try:
                    if not math.isclose(float(got), float(want), rel_tol=rel_tol, abs_tol=abs_tol):
                        param_bad.append(f"params.{key}: results={got!r} oracle={want!r}")
                except (TypeError, ValueError):
                    param_bad.append(f"params.{key}: results={got!r} oracle={want!r}")
    checks.append({
        "id": "returns.params", "ok": not param_bad, "bad": param_bad,
        "detail": (f"results.params 与 oracle 口径参数一致（{len(ret_params)} 项）"
                   if not param_bad else f"口径参数不一致 {len(param_bad)} 项"),
    })

    # ---------- C4/C5 收益明细
    return_rows = [r for r in rows if isinstance(r, Mapping)
                   and (bool(r.get("c4")) or bool(r.get("c5"))
                        or r.get("status") == "selected")]
    bad_c4c5: list[str] = []
    bad_metrics: list[str] = []
    bad_a_speed: list[str] = []
    uncovered: list[str] = []
    partial: list[str] = []
    input_errors: list[str] = []
    a_required = 0
    a_covered = 0
    a_uncovered: list[str] = []
    partial_set: set[str] = set()
    bad_keys: set[str] = set()
    input_error_keys: set[str] = set()
    for row in return_rows:
        key = f"{row.get('area')}:{row.get('code')}"
        entry = ret_indices.get(key)
        if entry is None:
            uncovered.append(key)
            if row.get("status") == "selected":
                a_uncovered.append(key)
            continue
        try:
            expected = recompute_returns_index(entry, params=ret_params)
        except OracleInputError as exc:
            input_errors.append(f"{key}: {exc}")
            input_error_keys.add(key)
            continue
        bad = compare_return_index(
            row, expected, abs_tol=abs_tol, rel_tol=rel_tol)
        # 可选输入未冻结：只在这些字段上标 unsupported，不误报 bad
        skip: set[str] = set()
        entry_map = entry if isinstance(entry, Mapping) else {}
        if "fin_points" not in entry_map:
            prod_has_fund = any(
                _quarter_field_nonnull(row.get(k), fld)
                for k in ("c4", "c5")
                for fld in _FUND_FIELDS)
            if prod_has_fund:
                skip.update(_FUND_FIELDS)
                skip.add("val_contrib_mean")
                unsupported.append({
                    "key": key, "scope": "returns.c4c5",
                    "fields": sorted(set(_FUND_FIELDS) | {"val_contrib_mean"}),
                    "reason": "return 输入未冻结 fin_points；生产已启用 fundamental_lookup 归因",
                })
        if "r_cp" not in entry_map:
            prod_has_total = any(
                _quarter_field_nonnull(row.get(k), fld)
                for k in ("c4", "c5") for fld in _TOTAL_FIELDS)
            if prod_has_total:
                skip.update(_TOTAL_FIELDS)
                unsupported.append({
                    "key": key, "scope": "returns.c4c5",
                    "fields": sorted(_TOTAL_FIELDS),
                    "reason": "return 输入未冻结 r_cp；生产 avg_total_ret/avg_div 非空",
                })
        if skip:
            # 重新比较并跳过 unsupported 字段
            bad = compare_return_index(
                row, expected, abs_tol=abs_tol, rel_tol=rel_tol,
                skip_fields=skip)
            partial.append(key)
            partial_set.add(key)
        row_bad: list[str] = []
        for msg in bad:
            row_bad.append(f"{key}.{msg}")
            bad_c4c5.append(f"{key}.{msg}")
        # 指标集合 / a_speed 可独立比对（不依赖归因字段）
        row_bad_metrics: list[str] = []
        low_expected = expected["low_metrics"]
        if list(row.get("low_metrics") or []) != list(low_expected):
            row_bad_metrics.append(
                f"{key}.low_metrics: 生产={row.get('low_metrics')!r} oracle={low_expected!r}")
        reached_c6 = bool(row.get("c6")) or row.get("status") == "selected"
        want_c4_metrics = list(low_expected) if reached_c6 else []
        want_c5_metrics = ["PE", "PB", "PS"] if reached_c6 else []
        if list(row.get("c4_metrics") or []) != want_c4_metrics:
            row_bad_metrics.append(
                f"{key}.c4_metrics: 生产={row.get('c4_metrics')!r} oracle={want_c4_metrics!r}")
        if list(row.get("c5_metrics") or []) != want_c5_metrics:
            row_bad_metrics.append(
                f"{key}.c5_metrics: 生产={row.get('c5_metrics')!r} oracle={want_c5_metrics!r}")
        bad_metrics.extend(row_bad_metrics)
        row_bad_a: list[str] = []
        if row.get("status") == "selected":
            a_required += 1
            got_a = row.get("a_speed")
            exp_a = expected["a_speed"]
            if got_a is None:
                row_bad_a.append(f"{key}.a_speed: 生产缺失 oracle={exp_a!r}")
            else:
                try:
                    ok_a = math.isclose(float(got_a), float(exp_a),
                                        rel_tol=rel_tol, abs_tol=abs_tol)
                except (TypeError, ValueError):
                    ok_a = False
                if not ok_a:
                    row_bad_a.append(
                        f"{key}.a_speed: 生产={got_a!r} oracle={exp_a!r}")
                else:
                    a_covered += 1
        bad_a_speed.extend(row_bad_a)
        if row_bad or row_bad_metrics or row_bad_a:
            bad_keys.add(key)
    if input_errors:
        bad_c4c5.extend(input_errors)
    covered_returns = sum(
        1 for row in return_rows
        if f"{row.get('area')}:{row.get('code')}" in ret_indices
        and f"{row.get('area')}:{row.get('code')}" not in partial_set
        and f"{row.get('area')}:{row.get('code')}" not in bad_keys
        and f"{row.get('area')}:{row.get('code')}" not in input_error_keys)

    checks.append({
        "id": "returns.c4c5",
        "ok": not bad_c4c5 and not uncovered and not partial,
        "bad": bad_c4c5,
        "detail": (
            f"c4/c5 rows required={len(return_rows)} covered={covered_returns} "
            f"partial={len(partial)} uncovered={len(uncovered)} bad={len(bad_c4c5)}"),
    })
    checks.append({
        "id": "returns.metrics",
        "ok": not bad_metrics and not uncovered and not input_errors,
        "bad": bad_metrics,
        "detail": (
            f"low_metrics/c4_metrics/c5_metrics bad={len(bad_metrics)} "
            f"uncovered={len(uncovered)}"),
    })
    checks.append({
        "id": "returns.a_speed",
        "ok": not bad_a_speed and not a_uncovered,
        "bad": bad_a_speed,
        "detail": (
            f"selected rows a_speed required={a_required} covered={a_covered} "
            f"uncovered={len(a_uncovered)} bad={len(bad_a_speed)}"),
    })

    # ---------- C6 财务
    c6_rows = [r for r in rows if isinstance(r, Mapping)
               and (r.get("c6") not in (None, {}, [])
                    or r.get("status") == "selected")]
    bad_c6: list[str] = []
    c6_uncovered: list[str] = []
    c6_input_errors: list[str] = []
    c6_unsupported_keys: list[str] = []
    covered_c6 = 0
    for row in c6_rows:
        key = f"{row.get('area')}:{row.get('code')}"
        entry = c6_indices.get(key)
        if entry is None:
            c6_uncovered.append(key)
            continue
        if not isinstance(row.get("c6"), Mapping) or not row.get("c6"):
            bad_c6.append(f"{key}.c6: 生产缺少 c6 对象（selected 行必须有）")
            continue
        try:
            expected_c6 = recompute_c6_index(entry)
        except OracleUnsupported as exc:
            c6_unsupported_keys.append(key)
            unsupported.append({
                "key": key, "scope": "c6.financial",
                "fields": list(exc.fields) or ["gap_observations"],
                "reason": exc.reason,
            })
            continue
        except OracleInputError as exc:
            c6_input_errors.append(f"{key}: {exc}")
            continue
        bad = compare_c6_index(
            row, expected_c6, abs_tol=abs_tol, rel_tol=rel_tol)
        for msg in bad:
            bad_c6.append(f"{key}.{msg}")
        # c6.metrics 与低区指标一致（已含在 c6 比较内，额外给 row.low_metrics 交叉检查）
        if list(row.get("low_metrics") or []) != list(expected_c6.get("metrics") or []):
            bad_c6.append(
                f"{key}.low_metrics: 生产={row.get('low_metrics')!r} "
                f"oracle={expected_c6.get('metrics')!r}")
        if not bad:
            covered_c6 += 1
    bad_c6.extend(c6_input_errors)
    checks.append({
        "id": "c6.financial",
        "ok": (not bad_c6 and not c6_uncovered and not c6_unsupported_keys),
        "bad": bad_c6,
        "detail": (
            f"c6 rows required={len(c6_rows)} covered={covered_c6} "
            f"uncovered={len(c6_uncovered)} unsupported={len(c6_unsupported_keys)} "
            f"bad={len(bad_c6)}"),
    })

    coverage = {
        "returns": {
            "required": len(return_rows),
            "covered": covered_returns,
            "partial": partial,
            "partial_count": len(partial),
            "uncovered": uncovered,
            "uncovered_count": len(uncovered),
            "input_errors": input_errors,
            "a_speed": {
                "required": a_required, "covered": a_covered,
                "uncovered": a_uncovered, "uncovered_count": len(a_uncovered),
            },
            "oracle_input_indices": len(ret_indices),
        },
        "c6": {
            "required": len(c6_rows),
            "covered": covered_c6,
            "uncovered": c6_uncovered,
            "uncovered_count": len(c6_uncovered),
            "unsupported": c6_unsupported_keys,
            "unsupported_count": len(c6_unsupported_keys),
            "input_errors": c6_input_errors,
            "oracle_input_indices": len(c6_indices),
        },
    }
    return {"checks": checks, "coverage": coverage, "unsupported": unsupported}


# ================================================================ 缓存 -> 冻结输入
def _read_json_maybe_gzip(path: pathlib.Path) -> Any:
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def _screen_rows_from_cache(root: pathlib.Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    base = root / "cache" / "screen"
    if not base.is_dir():
        return out
    for area_dir in sorted(base.iterdir()):
        if not area_dir.is_dir():
            continue
        for p in sorted(area_dir.glob("*.json")):
            try:
                obj = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            row = obj.get("row") if isinstance(obj, Mapping) else None
            if not isinstance(row, Mapping):
                continue
            area = str(row.get("area") or area_dir.name)
            code = str(row.get("code") or p.stem)
            out[f"{area}:{code}"] = dict(row)
    return out


def _normalize_keys(keys: Iterable[Any] | None) -> list[str] | None:
    if keys is None:
        return None
    out: list[str] = []
    for k in keys:
        if isinstance(k, str):
            out.append(k)
        else:
            area, code = k
            out.append(f"{area}:{code}")
    return out


def _load_daily_arrays(root: pathlib.Path, area: str, code: str) -> dict[str, list[Any]]:
    """读取冻结的原始日频缓存（cache/fundamental/{area}/{code}.json）。"""
    p = root / "cache" / "fundamental" / area / f"{code}.json"
    if not p.is_file():
        raise FileNotFoundError(f"缺少原始日频缓存：{p}")
    obj = _read_json_maybe_gzip(p)
    rows = obj.get("data") if isinstance(obj, Mapping) else obj
    if not isinstance(rows, list):
        raise OracleInputError(f"{p} 日频缓存不含行列表")
    by_date: dict[dt.date, tuple[Any, ...]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        d = _try_date(row.get("date"))
        if d is None:
            continue
        pe = _raw_num(row.get("pe_ttm.mcw"))
        pb = _raw_num(row.get("pb.mcw"))
        ps = _raw_num(row.get("ps_ttm.mcw"))
        # 与 contracts.normalize_daily 同口径：估值 0 视为缺失
        pe = None if pe == 0 else pe
        pb = None if pb == 0 else pb
        ps = None if ps == 0 else ps
        by_date[d] = (
            _raw_num(row.get("cp")), _raw_num(row.get("r_cp")),
            pe, pb, ps, _raw_num(row.get("mc")),
        )
    dates = sorted(by_date)
    if not dates:
        raise OracleInputError(f"{p} 没有任何合法日期行")
    return {
        "dates": [d.isoformat() for d in dates],
        "cp": [by_date[d][0] for d in dates],
        "r_cp": [by_date[d][1] for d in dates],
        "pe": [by_date[d][2] for d in dates],
        "pb": [by_date[d][3] for d in dates],
        "ps": [by_date[d][4] for d in dates],
        "_mc": [by_date[d][5] for d in dates],
        "_pb": [by_date[d][3] for d in dates],
    }


def _normalize_fs_rows(root: pathlib.Path, area: str, code: str) -> list[dict[str, Any]]:
    """把 cache/fs 的原始财务行按 normalize_fin 口径归一化成点列表。"""
    p = root / "cache" / "fs" / area / f"{code}.json"
    if not p.is_file():
        return []
    obj = _read_json_maybe_gzip(p)
    rows = obj.get("data") if isinstance(obj, Mapping) else obj
    if not isinstance(rows, list):
        return []
    dedup: dict[tuple[dt.date, dt.date], dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        visible = _try_date(row.get("reportDate"))
        period = _try_date(row.get("standardDate") or row.get("date"))
        if visible is None or period is None:
            continue
        q = row.get("q") if isinstance(row.get("q"), Mapping) else {}
        paths = {
            metric: financial_fields.paths_for(area, metric)
            for metric in financial_fields.METRICS
        }

        def fin(metric: str) -> float | None:
            for path in paths[metric]:
                value = _raw_num(_dig(q, path[2:] if path.startswith("q.") else path))
                if value is not None:
                    return value
            return None

        np_ttm = fin("PE")
        equity = fin("PB")
        revenue = fin("PS")
        if np_ttm is None and equity is None and revenue is None:
            continue
        dedup[(visible, period)] = {
            "period": period.isoformat(),
            "reportDate": visible.isoformat(),
            "visible_from": visible.isoformat(),
            "reportType": str(row.get("reportType") or row.get("report_type") or ""),
            "np_ttm": np_ttm, "equity": equity, "revenue_ttm": revenue,
        }
    return [dedup[k] for k in sorted(dedup, key=lambda x: (x[0], x[1]))]


def _fee_pct_from_cache(
    root: pathlib.Path, row: Mapping[str, Any]
) -> float | None:
    etf = row.get("etf") if isinstance(row.get("etf"), Mapping) else {}
    etf_code = str(etf.get("code") or "")
    if etf_code:
        p = root / "cache" / "etf" / f"{etf_code}.json"
        if p.is_file():
            try:
                rec = json.loads(p.read_text(encoding="utf-8")).get("data") or {}
            except (OSError, ValueError):
                rec = {}
            if (isinstance(rec, Mapping) and rec.get("fee_complete")
                    and rec.get("fee") is not None):
                v = _raw_num(rec.get("fee"))
                if v is not None:
                    return v
    if etf.get("fee") is not None:
        return _raw_num(etf.get("fee"))
    return None


def build_return_inputs_from_cache(
    root: str | pathlib.Path | None = None,
    *,
    keys: Iterable[Any] | None = None,
    params: Mapping[str, Any] | None = None,
    include_fundamentals: bool | None = None,
) -> dict[str, Any]:
    """从冻结缓存构造 ``return_oracle_inputs``。

    * ``root`` 默认仓库根目录；读 ``cache/fundamental``（原始日期轴/cp/r_cp/估值）、
      ``cache/screen``（选哪些指数、选中 ETF 代码、该行是否做过归因刷新）、
      ``cache/etf``（ETF 年费率）与 ``cache/fs``（仅入选行归因需要的财务点）。
    * ``keys`` 为空时选所有带 c4/c5 输出的指数；也可显式给 ``"area:code"``。
    * ``params`` 为空时用冻结默认口径（与 v463 results.params 一致）；生产冻结
      应把实际 ``results.params`` 传入或写入本字段。
    * ``include_fundamentals``：None=自动（仅 production 确实刷新过归因的 selected 行
      带 ``fin_points``；其他行生产归因字段为 None，不能带）；True=全部带；
      False=全部不带。
    """
    base = pathlib.Path(root) if root is not None else pathlib.Path(__file__).resolve().parent
    screen_rows = _screen_rows_from_cache(base)
    wanted = _normalize_keys(keys)
    if wanted is None:
        wanted = sorted(k for k, r in screen_rows.items()
                        if bool(r.get("c4")) or bool(r.get("c5")))
    norm_params = _normalize_params(params)
    indices: dict[str, Any] = {}
    for key in wanted:
        if ":" not in key:
            raise OracleInputError(f"key 必须是 area:code：{key!r}")
        area, code = key.split(":", 1)
        row = screen_rows.get(key)
        if row is None:
            raise FileNotFoundError(f"cache/screen 中没有 {key}")
        daily = _load_daily_arrays(base, area, code)
        fee_pct = _fee_pct_from_cache(base, row)
        if fee_pct is None:
            raise OracleInputError(f"{key} 取不到冻结 ETF 年费率（fee_complete?）")
        entry: dict[str, Any] = {
            "area": area, "code": code,
            "dates": daily["dates"], "cp": daily["cp"], "r_cp": daily["r_cp"],
            "pe": daily["pe"], "pb": daily["pb"], "ps": daily["ps"],
            "etf_fee_pct": fee_pct, "annual_fee": fee_pct / 100.0,
        }
        use_fin = (row.get("status") == "selected"
                   if include_fundamentals is None else bool(include_fundamentals))
        if use_fin:
            fin = _normalize_fs_rows(base, area, code)
            if fin:
                entry["fin_points"] = fin
        indices[key] = entry
    return {"schema": RETURN_INPUT_SCHEMA, "params": norm_params,
            "indices": indices}


def _ledger_observations(
    root: pathlib.Path, area: str, code: str, as_of: str
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """从 append-only fs_gaps ledger 取该指数 as_of 的最近一次观测。

    v465：ledger 若带 ``outcome``/``rows`` 原始观测，则把这些原始候选行原样冻结进
    c6_oracle_inputs（不带生产 state/detail/usable_rows），由 oracle 独立重分类。
    只有旧格式或确实缺原始行时，才退回 ``reported_state``（ultimately unsupported）。
    """
    p = root / "cache" / "fs_gaps" / "evidence.jsonl"
    if not p.is_file():
        return {}, {}
    latest: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if (e.get("code") != code or e.get("area") != area
                or str(e.get("as_of") or "") != as_of):
            continue
        per = str(e.get("period") or "")[:10]
        if not per:
            continue
        if per not in latest:
            order.append(per)
        latest[per] = e

    def _reported(e: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "outcome": "reported_state",
            "reported_state": str(e.get("state") or ""),
            "detail": str(e.get("detail") or ""),
            "raw_sha256": str(e.get("raw_sha256") or ""),
            "raw_rows": e.get("raw_rows"),
        }

    def _observation(e: Mapping[str, Any]) -> dict[str, Any]:
        state = str(e.get("state") or "")
        detail = str(e.get("detail") or "")
        raw_sha = str(e.get("raw_sha256") or "")
        raw_rows = e.get("raw_rows")
        outcome = str(e.get("outcome") or "")
        rows = e.get("rows")
        if outcome == "rows":
            if isinstance(rows, list):
                # 原始候选行 + 原始响应哈希，均由 oracle 自己重新分类/复算。
                out = {
                    "outcome": "rows", "raw_rows": len(rows),
                    "raw_sha256": raw_sha, "rows": rows,
                }
                if "raw_response" in e and e.get("raw_response") is not None:
                    out["raw_response"] = e["raw_response"]
                return out
            return _reported(e)
        if outcome == "empty":
            if raw_rows in (0, None) and not rows:
                out = {"outcome": "empty", "raw_sha256": raw_sha, "raw_rows": 0}
                if "raw_response" in e and e.get("raw_response") is not None:
                    out["raw_response"] = e["raw_response"]
                return out
            if isinstance(rows, list) and rows:
                out = {
                    "outcome": "rows", "raw_rows": len(rows),
                    "raw_sha256": raw_sha, "rows": rows,
                }
                if "raw_response" in e and e.get("raw_response") is not None:
                    out["raw_response"] = e["raw_response"]
                return out
            return _reported(e)
        if outcome == "no_data":
            return {"outcome": "no_data", "raw_sha256": raw_sha, "raw_rows": 0}
        if outcome == "error":
            return {"outcome": "error", "error_detail": detail}
        if outcome == "reported_state":
            return _reported(e)
        # 兼容没有 outcome 但已经冻结了 rows 的 ledger 行：仍只按原始行重判。
        if not outcome and isinstance(rows, list) and rows:
            out = {
                "outcome": "rows", "raw_rows": len(rows),
                "raw_sha256": raw_sha, "rows": rows,
            }
            if "raw_response" in e and e.get("raw_response") is not None:
                out["raw_response"] = e["raw_response"]
            return out
        # v464 及以前的 ledger 没有 outcome/rows：保留旧的降级路径。
        if state in ("E", "H") and (raw_rows in (0, None)):
            out = "no_data" if "无数据" in detail else "empty"
            return {
                "outcome": out, "raw_sha256": raw_sha,
                "raw_rows": 0 if raw_rows is None else int(raw_rows),
            }
        if state == "D":
            return {"outcome": "error", "error_detail": detail}
        return _reported(e)

    observations: dict[str, dict[str, Any]] = {}
    first = None
    for per in order:
        e = latest[per]
        if first is None:
            first = e
        observations[per] = _observation(e)
    request: dict[str, Any] = {}
    if first is not None:
        request_metrics = list(gap_query_metrics(area))
        for per in order:
            mm = latest[per].get("metrics")
            if (isinstance(mm, list) and mm
                    and all(isinstance(x, str) for x in mm)):
                request_metrics = list(mm)
                break
        request = {
            "fs_table_type": str(first.get("subtype") or ""),
            "metrics": request_metrics,
            "url": str(first.get("url") or ""),
        }
    return observations, request


def build_c6_inputs_from_cache(
    root: str | pathlib.Path | None = None,
    *,
    keys: Iterable[Any] | None = None,
) -> dict[str, Any]:
    """从冻结缓存构造 ``c6_oracle_inputs``。

    原始财务点来自 ``cache/fs``（按 normalize_fin 口径归一化，扣掉全空字段点）；
    缺口观测来自 ``cache/fs_gaps/evidence.jsonl`` 中同一 ``as_of`` 的最新一条。
    v465 起 ledger 对非空响应冻结 ``outcome=rows`` + 整包原始 ``rows`` 候选行
    （以及整包响应对象规范哈希 ``raw_sha256``），这里原样转成 ``gap_observations``，
    由 oracle 独立重判 B/C/H/D；空响应继续用 ``empty``/``no_data`` 回执。
    ledger 只有状态/哈希、没有原始返回行时（旧格式或原始行丢失），才标为
    ``reported_state``，由 oracle 报 unsupported。
    """
    base = pathlib.Path(root) if root is not None else pathlib.Path(__file__).resolve().parent
    screen_rows = _screen_rows_from_cache(base)
    wanted = _normalize_keys(keys)
    if wanted is None:
        wanted = sorted(k for k, r in screen_rows.items() if bool(r.get("c6")))
    indices: dict[str, Any] = {}
    for key in wanted:
        if ":" not in key:
            raise OracleInputError(f"key 必须是 area:code：{key!r}")
        area, code = key.split(":", 1)
        row = screen_rows.get(key)
        if row is None:
            raise FileNotFoundError(f"cache/screen 中没有 {key}")
        fin = _normalize_fs_rows(base, area, code)
        if not fin and (base / "cache" / "fs" / area / f"{code}.json").is_file():
            # 文件存在但没有可用点：让 oracle 按不足两期处理也可以；保留空列表
            pass
        as_of = str(row.get("data_end") or "")
        if not as_of:
            raise OracleInputError(f"{key} 无 data_end，无法确定 as_of")
        observations, request = _ledger_observations(base, area, code, as_of)
        entry: dict[str, Any] = {
            "area": area, "code": code, "as_of": as_of,
            "low_metrics": list(row.get("low_metrics") or []),
            "fin_points": fin,
        }
        if observations:
            entry["gap_observations"] = observations
            entry["gap_request"] = request
        indices[key] = entry
    return {"schema": C6_INPUT_SCHEMA, "indices": indices}


# ================================================================ C6 evidence ↔ P1a raw 交叉绑定
def _is_sha256_hex(value: Any) -> bool:
    return (isinstance(value, str) and len(value) == 64
            and all(c in "0123456789abcdef" for c in value))


def _url_path_of(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if "://" in s:
        from urllib.parse import urlsplit
        return urlsplit(s).path
    return s.split("?", 1)[0]


def _p1a_receipt_id(receipt: Mapping[str, Any]) -> str:
    return str(receipt.get("receipt_id") or receipt.get("txn_id") or "")


def _p1a_receipt_params(receipt: Mapping[str, Any]) -> Mapping[str, Any]:
    rp = receipt.get("request_params_redacted")
    if isinstance(rp, Mapping):
        for key in ("payload_redacted", "payload"):
            payload = rp.get(key)
            if isinstance(payload, Mapping):
                return payload
        if any(k in rp for k in ("stockCodes", "stockCode", "startDate", "endDate",
                                 "metricsList")):
            return rp
    payload = receipt.get("request_payload_redacted")
    if isinstance(payload, Mapping):
        return payload
    return {}


def _p1a_receipt_path(receipt: Mapping[str, Any]) -> str:
    for key in ("raw_response_path", "raw_path", "raw_file", "raw_body_path"):
        v = receipt.get(key)
        if isinstance(v, str) and v:
            return v
    return ""


def _p1a_receipt_hashes(receipt: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ("canonical_payload_sha256", "raw_response_sha256",
                "raw_decoded_sha256", "raw_stored_sha256"):
        v = receipt.get(key)
        if _is_sha256_hex(v):
            out.add(str(v))
    return out


def _p1a_request_matches(
    receipt: Mapping[str, Any], *,
    area: str, code: str, period: str, start_date: str,
    endpoint_path: str, metrics: Sequence[str],
    allow_unsuccessful: bool = False,
) -> bool:
    """收据是否对应「该指数、该报告期、该表类型、该 metricsList」这次定向查询。"""
    if str(receipt.get("domain") or "") not in ("", "index_fs"):
        return False
    if receipt.get("area") not in (None, "") and str(receipt.get("area")) != area:
        return False
    if receipt.get("success") is False and not allow_unsuccessful:
        return False
    payload = _p1a_receipt_params(receipt)
    stocks = payload.get("stockCodes")
    if isinstance(stocks, Sequence) and not isinstance(stocks, (str, bytes)):
        if code not in [str(x) for x in stocks]:
            return False
    elif payload.get("stockCode") not in (None, ""):
        if str(payload.get("stockCode")) != code:
            return False
    else:
        ik = str(receipt.get("input_key") or "")
        if ik:
            if ik not in (code, f"{area}:{code}"):
                return False
        elif not (receipt.get("endpoint") or receipt.get("url_path")):
            return False
    ik = str(receipt.get("input_key") or "")
    if ik and ik not in (code, f"{area}:{code}"):
        return False
    for field, want in (("startDate", start_date), ("endDate", period)):
        got = payload.get(field)
        if got not in (None, "") and str(got)[:10] != want:
            return False
    ml = payload.get("metricsList")
    if ml is not None:
        if not isinstance(ml, Sequence) or isinstance(ml, (str, bytes)):
            return False
        if sorted(str(x) for x in ml) != sorted(str(x) for x in metrics):
            return False
    got_path = _url_path_of(receipt.get("endpoint") or receipt.get("url_path")
                            or receipt.get("url"))
    if endpoint_path:
        if got_path and got_path.rstrip("/") != endpoint_path.rstrip("/"):
            return False
    elif got_path and "/index/fs/" not in got_path:
        return False
    return True


def _p1a_load_receipts(
    receipts_or_ledger: Any,
    *,
    root: pathlib.Path | None,
    trace_dir: pathlib.Path | None,
) -> dict[str, Any]:
    """把 refs（ledger/ receipts 列表/trace 目录/索引文件）读成统一 receipt 列表。"""
    explicit_dirs: list[pathlib.Path] = []
    for d in (trace_dir, os.environ.get("IIA_P1A_TRACE_DIR", "").strip()):
        if d:
            p = pathlib.Path(d)
            if p.is_dir():
                explicit_dirs.append(p.resolve())
    meta: Mapping[str, Any] = {}
    loaded_path: pathlib.Path | None = None

    def _trace_rows(td: pathlib.Path) -> list[dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        idx = td / "p1a_transactions.json"
        if idx.is_file():
            try:
                idx_obj = json.loads(idx.read_text(encoding="utf-8"))
                for r in (idx_obj.get("transactions") or []):
                    if isinstance(r, Mapping):
                        rid = _p1a_receipt_id(r) or str(len(out))
                        out[rid] = dict(r)
            except (OSError, ValueError):
                out = {}
        if not out:
            for fp in sorted(td.glob("transactions-*.jsonl")):
                try:
                    lines = fp.read_text(encoding="utf-8",
                                         errors="replace").splitlines()
                except OSError:
                    continue
                for line in lines:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(r, Mapping):
                        rid = _p1a_receipt_id(r) or str(len(out))
                        out[rid] = dict(r)
        return list(out.values())

    receipts: list[dict[str, Any]] = []
    arg = receipts_or_ledger
    if isinstance(arg, (str, pathlib.Path)):
        p = pathlib.Path(arg)
        if p.is_dir():
            loaded_path = p.resolve()
            explicit_dirs.insert(0, loaded_path)
            receipts = _trace_rows(loaded_path)
            arg = None
        elif p.is_file():
            loaded_path = p.resolve()
            if p.suffix.lower() == ".jsonl":
                for line in p.read_text(encoding="utf-8",
                                        errors="replace").splitlines():
                    if line.strip():
                        try:
                            o = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(o, Mapping):
                            receipts.append(dict(o))
                arg = None
            else:
                obj = json.loads(p.read_text(encoding="utf-8"))
                arg = obj
        else:
            raise FileNotFoundError(f"P1a tree/ledger 不存在：{p}")
    if isinstance(arg, Mapping):
        if isinstance(arg.get("receipts"), list):
            receipts = [dict(x) for x in arg["receipts"] if isinstance(x, Mapping)]
            meta = arg
        elif isinstance(arg.get("transactions"), list):
            receipts = [dict(x) for x in arg["transactions"] if isinstance(x, Mapping)]
            meta = arg
        elif any(k in arg for k in ("receipt_id", "txn_id", "raw_response_sha256")):
            receipts = [dict(arg)]
            meta = arg
        elif not receipts:
            meta = arg
    elif isinstance(arg, (list, tuple)):
        receipts = [dict(x) for x in arg if isinstance(x, Mapping)]
    elif arg is None:
        if not receipts:
            for d in explicit_dirs[:1]:
                receipts = _trace_rows(d)
    elif arg is not None:
        raise OracleInputError(f"receipts_or_ledger 类型不支持：{type(arg).__name__}")

    # raw 回执归档目录：显式 trace_dir/env、ledger.archive_rel、以及 ledger 文件所在目录
    archive_dirs: list[pathlib.Path] = []

    def _add_dir(candidate: Any) -> None:
        try:
            cp = pathlib.Path(str(candidate)).expanduser()
        except (TypeError, ValueError):
            return
        try:
            if cp.is_dir():
                rp = cp.resolve()
                if rp not in archive_dirs:
                    archive_dirs.append(rp)
        except OSError:
            return

    for d in explicit_dirs:
        _add_dir(d)
    if isinstance(meta, Mapping):
        for key in ("archive_dir", "trace_dir", "archive_path"):
            v = meta.get(key)
            if v:
                _add_dir(v)
        archive_rel = meta.get("archive_rel")
        if isinstance(archive_rel, str) and archive_rel:
            ar = pathlib.Path(archive_rel)
            if ar.is_absolute():
                _add_dir(ar)
            else:
                bases: list[pathlib.Path] = []
                if root is not None:
                    bases.append(pathlib.Path(root))
                bases.append(pathlib.Path(__file__).resolve().parent)
                bases.append(pathlib.Path.cwd())
                if loaded_path is not None:
                    bases.extend([loaded_path.parent, *loaded_path.parents])
                for base in bases:
                    _add_dir(base / ar)
    if loaded_path is not None:
        _add_dir(loaded_path if loaded_path.is_dir() else loaded_path.parent)

    return {
        "receipts": receipts,
        "archive_dirs": archive_dirs,
        "loaded_path": loaded_path,
        "available": bool(receipts),
    }


def _p1a_raw_candidates(
    receipt: Mapping[str, Any], archive_dirs: Sequence[pathlib.Path],
    discovery_dirs: Sequence[pathlib.Path],
) -> list[pathlib.Path]:
    rel = _p1a_receipt_path(receipt)
    if not rel:
        return []
    rp = pathlib.Path(rel)
    out: list[pathlib.Path] = []
    if rp.is_absolute():
        out.append(rp)
    else:
        for d in list(archive_dirs) + list(discovery_dirs):
            for cand in (d / rp, d / "raw" / rp.name):
                if cand not in out:
                    out.append(cand)
    return out


def _p1a_receipt_against_hash(
    receipt: Mapping[str, Any], raw_sha: str,
    *, archive_dirs: Sequence[pathlib.Path],
    discovery_dirs: Sequence[pathlib.Path],
    obs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """验证一条同查询 txn 的原始响应是否等于 c6 evidence 的 raw_sha256。

    evidence.raw_sha256 是生产 fs_gaps 对完整 JSON 响应对象的规范哈希
    ``sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True))``；P1a receipt
    记录的是 wire/decoded 原字节哈希。这里优先从归档 raw 字节重算「解码 JSON →
    规范对象哈希」并与 evidence 对齐，同时校验 receipt 的 wire/decoded/stored 哈希；
    如果传入的 refs 只含哈希没有 raw 归档，则只接受与 receipt 哈希的直接相等。
    """
    hashes = _p1a_receipt_hashes(receipt)
    direct = raw_sha in hashes
    file_bytes: bytes | None = None
    used_path = ""
    for cand in _p1a_raw_candidates(receipt, archive_dirs, discovery_dirs):
        try:
            if cand.is_file():
                file_bytes = cand.read_bytes()
                used_path = str(cand)
                break
        except OSError:
            continue
    if file_bytes is None:
        for key in ("raw_body", "raw_body_text", "raw_response_text"):
            v = receipt.get(key)
            if isinstance(v, (bytes, bytearray)):
                file_bytes = bytes(v)
                break
            if isinstance(v, str):
                file_bytes = v.encode("utf-8")
                break
    if file_bytes is None and isinstance(receipt.get("raw_response"), Mapping):
        canon = hashlib.sha256(json.dumps(
            receipt["raw_response"], ensure_ascii=False,
            sort_keys=True).encode("utf-8")).hexdigest()
        if canon == raw_sha or direct:
            return {"ok": True, "match": "raw_response_object",
                    "canonical_object_sha256": canon,
                    "raw_response_sha256": str(receipt.get("raw_response_sha256") or ""),
                    "canonical_payload_sha256": str(
                        receipt.get("canonical_payload_sha256")
                        or receipt.get("raw_decoded_sha256") or "")}
        return {"ok": False, "reason": "receipt.raw_response 规范哈希与 evidence.raw_sha256 不一致"}
    if file_bytes is None:
        if direct:
            return {"ok": True, "match": "direct_hash",
                    "canonical_object_sha256": "",
                    "raw_response_sha256": str(receipt.get("raw_response_sha256") or ""),
                    "canonical_payload_sha256": str(
                        receipt.get("canonical_payload_sha256")
                        or receipt.get("raw_decoded_sha256") or "")}
        return {"ok": False, "reason": "raw 响应正文字节不可得，且 receipt 哈希与 evidence.raw_sha256 不匹配"}

    file_sha = hashlib.sha256(file_bytes).hexdigest()
    stored_exp = str(receipt.get("raw_stored_sha256") or "")
    wire_exp = str(receipt.get("raw_response_sha256") or "")
    if _is_sha256_hex(stored_exp):
        if file_sha != stored_exp:
            return {"ok": False, "reason": "raw 归档文件 sha 与 receipt.raw_stored_sha256 不一致"}
    if _is_sha256_hex(wire_exp) and not receipt.get("raw_redacted"):
        if file_sha != wire_exp:
            return {"ok": False, "reason": "raw 归档文件 sha 与 receipt.raw_response_sha256 不一致"}
    if receipt.get("raw_redacted") and not _is_sha256_hex(stored_exp):
        return {"ok": False, "reason": "redacted raw 缺少 raw_stored_sha256，无法验证归档字节"}
    if not _is_sha256_hex(stored_exp) and not _is_sha256_hex(wire_exp):
        return {"ok": False, "reason": "receipt 缺少 raw 响应哈希，无法验证 raw 字节"}
    try:
        decoded = gzip.decompress(file_bytes) if file_bytes[:2] == b"\x1f\x8b" else file_bytes
        decoded_sha = hashlib.sha256(decoded).hexdigest()
        obj = json.loads(decoded.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return {"ok": False, "reason": f"raw 正文不可解码为 JSON：{type(exc).__name__}"}
    canon_sha = hashlib.sha256(json.dumps(
        obj, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    if (obs is not None and isinstance(obs.get("rows"), list)
            and isinstance(obj, Mapping)):
        raw_data = obj.get("data") or []
        if isinstance(raw_data, dict):
            raw_data = [raw_data]
        if not isinstance(raw_data, list) or obs["rows"] != raw_data:
            return {"ok": False,
                    "reason": "evidence.rows 与 P1a raw 正文 data 不一致"}
    elif (obs is not None and obs.get("outcome") == "empty"
            and isinstance(obj, Mapping)):
        # v470 H2 邻接加固：outcome=empty(E/H) 的 raw 正文 data 必须为空，
        # 否则“空回执未披露”可借任意非空响应的 hash 绑定冒充 E。
        raw_data = obj.get("data") or []
        if isinstance(raw_data, dict):
            raw_data = [raw_data]
        if raw_data:
            return {"ok": False,
                    "reason": "outcome=empty 但 P1a raw 正文 data 非空"}
    raw_dec_exp = str(receipt.get("raw_decoded_sha256") or "")
    if _is_sha256_hex(raw_dec_exp) and decoded_sha != raw_dec_exp:
        return {"ok": False, "reason": "raw 解码字节 sha 与 receipt.raw_decoded_sha256 不一致"}
    canon_exp = str(receipt.get("canonical_payload_sha256") or "")
    if _is_sha256_hex(canon_exp) and canon_exp not in (decoded_sha, canon_sha, file_sha):
        return {"ok": False, "reason": "receipt.canonical_payload_sha256 与 raw 正文/规范对象不一致"}
    if canon_sha != raw_sha and not direct:
        return {"ok": False, "reason": "raw 正文规范哈希与 evidence.raw_sha256 不一致"}
    return {
        "ok": True,
        "match": ("raw_body_canonical_json" if canon_sha == raw_sha
                  else "raw_body_direct_hash"),
        "canonical_object_sha256": canon_sha,
        "raw_response_sha256": wire_exp,
        "raw_stored_sha256": stored_exp or file_sha,
        "decoded_bytes_sha256": decoded_sha,
        "canonical_payload_sha256": canon_exp or decoded_sha,
        "raw_file": used_path,
    }


def _p1a_verified_raw_bytes(
    receipt: Mapping[str, Any], *, archive_dirs: Sequence[pathlib.Path],
    discovery_dirs: Sequence[pathlib.Path],
) -> tuple[bytes | None, str]:
    """读 receipt 指向的 raw 字节并核对 receipt 自报哈希；失败返回 (None, 原因)。"""
    file_bytes: bytes | None = None
    used_path = ""
    for cand in _p1a_raw_candidates(receipt, archive_dirs, discovery_dirs):
        try:
            if cand.is_file():
                file_bytes = cand.read_bytes()
                used_path = str(cand)
                break
        except OSError:
            continue
    if file_bytes is None:
        for key in ("raw_body", "raw_body_text", "raw_response_text"):
            v = receipt.get(key)
            if isinstance(v, (bytes, bytearray)):
                file_bytes = bytes(v)
                break
            if isinstance(v, str):
                file_bytes = v.encode("utf-8")
                break
    if file_bytes is None:
        return None, "raw 响应正文字节不可得"
    file_sha = hashlib.sha256(file_bytes).hexdigest()
    stored_exp = str(receipt.get("raw_stored_sha256") or "")
    wire_exp = str(receipt.get("raw_response_sha256") or "")
    if _is_sha256_hex(stored_exp) and file_sha != stored_exp:
        return None, "raw 归档文件 sha 与 receipt.raw_stored_sha256 不一致"
    if _is_sha256_hex(wire_exp) and not receipt.get("raw_redacted"):
        if file_sha != wire_exp:
            return None, "raw 归档文件 sha 与 receipt.raw_response_sha256 不一致"
    if receipt.get("raw_redacted") and not _is_sha256_hex(stored_exp):
        return None, "redacted raw 缺少 raw_stored_sha256，无法验证归档字节"
    if not _is_sha256_hex(stored_exp) and not _is_sha256_hex(wire_exp):
        return None, "receipt 缺少 raw 响应哈希，无法验证 raw 字节"
    return file_bytes, used_path


def _p1a_receipt_is_no_data(
    receipt: Mapping[str, Any], *, archive_dirs: Sequence[pathlib.Path],
    discovery_dirs: Sequence[pathlib.Path],
) -> tuple[bool, str]:
    """v470 H2：核验同查询回执的原始响应确为理杏仁 NoData 业务错误。

    ``outcome=no_data`` 由生产侧捕获 ``data_source._NoData`` 产生：HTTP 200 且 JSON
    ``error.name`` 含 ``NoData`` 或 ``error.message`` 含 ``no data``。必须从归档 raw
    正文重新验证，不能凭生产自报把任意响应当作 E（未披露）而放行 C6。
    """
    raw, why = _p1a_verified_raw_bytes(receipt, archive_dirs=archive_dirs,
                                       discovery_dirs=discovery_dirs)
    if raw is None:
        return False, why or "raw 回执不可读"
    try:
        decoded = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        obj = json.loads(decoded.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return False, f"raw 正文不可解码为 JSON：{type(exc).__name__}"
    if not isinstance(obj, Mapping):
        return False, "raw 正文不是 JSON 对象"
    err = obj.get("error")
    if not isinstance(err, Mapping):
        return False, "raw 响应不含 error 对象，不是 NoData"
    name = str(err.get("name") or "")
    msg = str(err.get("message") or "")
    if "NoData" in name or "no data" in msg.lower():
        return True, ""
    return False, f"raw 响应不是 NoData 业务错误（name={name[:60]!r}）"


def bind_c6_to_p1a(
    c6_inputs: Mapping[str, Any],
    receipts_or_ledger: Any = None,
    *,
    root: str | pathlib.Path | None = None,
    trace_dir: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """C6 evidence.raw_sha256 ↔ P1a raw 响应回执交叉绑定（v465）。

    ``receipts_or_ledger`` 可为：p1a_raw_receipts ledger 对象或 JSON 路径、receipts
    列表、trace 目录（含 p1a_transactions.json / transactions-*.jsonl + raw/）、
    trace 索引对象；None 时只尝试环境变量 ``IIA_P1A_TRACE_DIR``。对 C6 中每条带
    ``raw_sha256`` 的 gap observation，按 area/code/period 找到对应 index_fs 查询
    的 txn（request stockCodes/startDate/endDate/metricsList/endpoint 全部核对），
    再用归档 raw 字节重算规范化 JSON 对象哈希并与 evidence.raw_sha256 对齐，同时
    校验 wire/decoded/stored 哈希。篡改 evidence 哈希、receipt 哈希或 raw 正文都会
    使该条绑定失败。

    返回 ``{"ok","available","bad","bindings","checked","bound","skipped","detail"}``；
    ``ok=False`` 表示存在不匹配/漏绑定，不是异常；ledger 完全不可用时
    ``available=False, ok=True``（调用方应结合 available 披露覆盖范围）。
    """
    if not isinstance(c6_inputs, Mapping):
        raise OracleInputError("c6_inputs 必须是 Mapping")
    indices = c6_inputs.get("indices")
    if not isinstance(indices, Mapping):
        raise OracleInputError("c6_inputs.indices 必须是对象")
    if trace_dir is not None and not pathlib.Path(trace_dir).is_dir():
        raise FileNotFoundError(f"trace_dir 不存在：{trace_dir}")
    root_p = pathlib.Path(root) if root is not None else None
    loaded = _p1a_load_receipts(
        receipts_or_ledger, root=root_p,
        trace_dir=pathlib.Path(trace_dir) if trace_dir is not None else None,
    )
    receipts: list[dict[str, Any]] = loaded["receipts"]
    archive_dirs: list[pathlib.Path] = loaded["archive_dirs"]
    result: dict[str, Any] = {
        "ok": True, "available": bool(receipts), "bad": [], "bindings": {},
        "checked": 0, "bound": 0, "skipped": [], "detail": "",
    }
    if not receipts:
        result["detail"] = "P1a raw ledger/trace 不可用（未提供且 IIA_P1A_TRACE_DIR 未命中），跳过交叉绑定"
        return result

    discovery_dirs: list[pathlib.Path] = list(archive_dirs)
    bases: list[pathlib.Path] = []
    if root_p is not None:
        bases.append(root_p)
    bases.extend([pathlib.Path(__file__).resolve().parent, pathlib.Path.cwd()])
    for base in bases:
        td = base / ".iia_traces"
        try:
            if td.is_dir():
                for child in td.iterdir():
                    if child.is_dir() and child not in discovery_dirs:
                        discovery_dirs.append(child)
        except OSError:
            continue

    bad: list[str] = result["bad"]
    skipped: list[str] = result["skipped"]
    checked = bound = 0
    for key in sorted(indices, key=str):
        entry = indices[key]
        if not isinstance(entry, Mapping):
            bad.append(f"{key}: c6 entry 不是对象")
            continue
        raw_obs = entry.get("gap_observations")
        if not isinstance(raw_obs, Mapping) or not raw_obs:
            continue
        area = str(entry.get("area") or str(key).split(":", 1)[0])
        code = str(entry.get("code") or (str(key).split(":", 1)[1]
                                         if ":" in str(key) else str(key)))
        req = entry.get("gap_request")
        req = req if isinstance(req, Mapping) else {}
        endpoint_path = _url_path_of(req.get("url"))
        metrics = req.get("metrics")
        if not isinstance(metrics, Sequence) or isinstance(metrics, (str, bytes)):
            metrics = list(gap_query_metrics(area))
        for iso in sorted(raw_obs, key=str):
            obs = raw_obs[iso]
            raw_sha = str(obs.get("raw_sha256") or "") if isinstance(obs, Mapping) else ""
            outcome = str(obs.get("outcome") or "") if isinstance(obs, Mapping) else ""
            if outcome == "no_data":
                # v470 H2：E(未披露) 的 no_data 观察没有 raw_sha256，也必须绑定到
                # 同查询的 P1a 原始回执，并从归档 raw 正文重新确认是 NoData 业务错误；
                # 既不能 skipped ok，也不能凭 raw_sha 指向任意普通响应就放行。
                checked += 1
                period = _try_date(iso)
                if period is None:
                    bad.append(f"{key}:{iso}: gap period 非法，无法定位 P1a txn")
                    continue
                start_date = dt.date(period.year, period.month - 2, 1).isoformat()
                candidates = [
                    r for r in receipts
                    if _p1a_request_matches(
                        r, area=area, code=code, period=period.isoformat(),
                        start_date=start_date, endpoint_path=endpoint_path,
                        metrics=metrics, allow_unsuccessful=True)
                ]
                if not candidates:
                    bad.append(
                        f"{key}:{iso}: outcome=no_data 未找到对应 P1a index_fs txn"
                        f"（code={code} startDate={start_date} endDate={period.isoformat()}）")
                    continue
                matched_nd: list[tuple[dict[str, Any], dict[str, Any]]] = []
                failures: list[str] = []
                for receipt in candidates:
                    m: dict[str, Any] = {"ok": True}
                    if raw_sha:
                        m = _p1a_receipt_against_hash(
                            receipt, raw_sha, archive_dirs=archive_dirs,
                            discovery_dirs=discovery_dirs, obs=None)
                        if not m.get("ok"):
                            failures.append(
                                f"{_p1a_receipt_id(receipt) or '?'}:{m.get('reason') or 'mismatch'}")
                            continue
                    ok_nd, why_nd = _p1a_receipt_is_no_data(
                        receipt, archive_dirs=archive_dirs, discovery_dirs=discovery_dirs)
                    if not ok_nd:
                        failures.append(
                            f"{_p1a_receipt_id(receipt) or '?'}:{why_nd or 'not_no_data'}")
                        continue
                    matched_nd.append((receipt, m))
                if not matched_nd:
                    bad.append(
                        f"{key}:{iso}: outcome=no_data 未找到对应的 P1a NoData 原始回执"
                        f"（候选 {len(candidates)} 条：{'；'.join(failures[:4])}）")
                    continue
                matched_nd.sort(key=lambda rm: (
                    str(rm[0].get("fetch_started_at") or rm[0].get("started_at") or ""),
                    _p1a_receipt_id(rm[0])))
                receipt, m = matched_nd[0]
                binding = {
                    "receipt_id": _p1a_receipt_id(receipt),
                    "txn_ids": sorted({_p1a_receipt_id(r) for r, _m in matched_nd if _p1a_receipt_id(r)}),
                    "raw_sha256": raw_sha,
                    "canonical_object_sha256": m.get("canonical_object_sha256") or "",
                    "p1a_raw_response_sha256": str(
                        receipt.get("raw_response_sha256") or m.get("raw_response_sha256") or ""),
                    "p1a_canonical_payload_sha256": str(
                        receipt.get("canonical_payload_sha256") or m.get("canonical_payload_sha256") or ""),
                    "p1a_decoded_bytes_sha256": m.get("decoded_bytes_sha256") or "",
                    "match": "raw_body_no_data_error",
                    "raw_file": m.get("raw_file") or "",
                }
                result["bindings"].setdefault(key, {})[iso] = binding
                bound += 1
                continue
            if not raw_sha:
                if outcome in ("rows", "empty"):
                    bad.append(
                        f"{key}:{iso}: outcome={outcome} 缺 raw_sha256，无法与 P1a raw 回执绑定")
                else:
                    skipped.append(f"{key}:{iso}:no_raw_sha256")
                continue
            checked += 1
            period = _try_date(iso)
            if period is None:
                bad.append(f"{key}:{iso}: gap period 非法，无法定位 P1a txn")
                continue
            start_date = dt.date(period.year, period.month - 2, 1).isoformat()
            candidates = [
                r for r in receipts
                if _p1a_request_matches(
                    r, area=area, code=code, period=period.isoformat(),
                    start_date=start_date, endpoint_path=endpoint_path,
                    metrics=metrics)
            ]
            if not candidates:
                bad.append(
                    f"{key}:{iso}: 未找到对应 P1a index_fs txn"
                    f"（code={code} startDate={start_date} endDate={period.isoformat()}）")
                continue
            matched: list[tuple[dict[str, Any], dict[str, Any]]] = []
            failures: list[str] = []
            for receipt in candidates:
                m = _p1a_receipt_against_hash(
                    receipt, raw_sha, archive_dirs=archive_dirs,
                    discovery_dirs=discovery_dirs,
                    obs=obs if isinstance(obs, Mapping) else None)
                if m.get("ok"):
                    matched.append((receipt, m))
                else:
                    failures.append(
                        f"{_p1a_receipt_id(receipt) or '?'}:{m.get('reason') or 'mismatch'}")
            if not matched:
                bad.append(
                    f"{key}:{iso}: raw_sha256={raw_sha} 与对应 P1a txn 的 raw 响应不匹配"
                    f"（候选 {len(candidates)} 条：{'；'.join(failures[:4])}）")
                continue
            matched.sort(key=lambda rm: (
                str(rm[0].get("fetch_started_at") or rm[0].get("started_at") or ""),
                _p1a_receipt_id(rm[0])))
            receipt, match = matched[0]
            binding: dict[str, Any] = {
                "receipt_id": _p1a_receipt_id(receipt),
                "txn_ids": sorted({_p1a_receipt_id(r) for r, _m in matched if _p1a_receipt_id(r)}),
                "raw_sha256": raw_sha,
                "canonical_object_sha256": match.get("canonical_object_sha256") or "",
                "p1a_raw_response_sha256": match.get("raw_response_sha256") or "",
                "p1a_canonical_payload_sha256": match.get("canonical_payload_sha256") or "",
                "p1a_decoded_bytes_sha256": match.get("decoded_bytes_sha256") or "",
                "match": match.get("match") or "",
                "raw_file": match.get("raw_file") or "",
            }
            result["bindings"].setdefault(key, {})[iso] = binding
            bound += 1
    result["checked"] = checked
    result["bound"] = bound
    result["ok"] = not bad
    result["detail"] = (
        f"P1a raw 交叉绑定：checked={checked} bound={bound} bad={len(bad)} "
        f"skipped={len(skipped)} available={result['available']}")
    return result


def build_oracle_inputs_from_cache(
    root: str | pathlib.Path | None = None,
    *,
    keys: Iterable[Any] | None = None,
    params: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """一次构造 return 与 c6 两类冻结输入（供生产冻结器/测试直接调用）。"""
    return {
        "return_oracle_inputs": build_return_inputs_from_cache(
            root, keys=keys, params=params),
        "c6_oracle_inputs": build_c6_inputs_from_cache(root, keys=keys),
    }
