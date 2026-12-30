# -*- coding: utf-8 -*-
"""v464：功能一（估值分布）全历史独立 oracle 回归。

覆盖：
  * 冻结输入 build_inputs / write_inputs / load_inputs 结构与原始值不变；
  * 独立原语：PC估值排序（非负在前、负值在后）、平均秩、PE/PB/PS 按累计
    有效观测（非缺失、非零）达到 100 个暖机（DYR 等自然序保留按行位置）、
    缺失不填充、门控端点、五区端点、偶数偏低中位数；
  * 小数据端到端：numpy 与纯 Python 两后端一致，并与测试内朴素重算一致，
    含门控、五区、denom、中位数、中位分位、全市场单池、零值缺失、各指标
    实际末端保留（不裁剪、不做三指标最小末日对齐）；
  * verify_distribution：正确通过；history / number_manifest / inputs 篡改可检出；
  * 真实仓库 cache/fundamental（14 只 pre-2000 用 raw_fundamental）重建 inputs，
    与当前 VERSION 同版最新 reports_distribution 的 history_manifest / number_manifest 全量一致。
"""
from __future__ import annotations

import bisect
import copy
import datetime as dt
import gzip
import json
import math
import pathlib
import time
from types import SimpleNamespace

import pytest

import distribution_oracle as DO

REPO = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_benchmark_open():
    """基准观测是进程级全局状态：每个用例后恢复，避免污染日期门槛相关测试。"""
    import valuation_window as _vw
    old = dict(getattr(_vw, "_BENCHMARK_OPEN", {}))
    yield
    if hasattr(_vw, "_BENCHMARK_OPEN"):
        _vw._BENCHMARK_OPEN.clear()
        _vw._BENCHMARK_OPEN.update(old)
HAS_NUMPY = getattr(DO, "_np", None) is not None
BACKENDS = ["python"] + (["numpy"] if HAS_NUMPY else [])


# ------------------------------------------------------------------ 测试夹具/独立参考

def _days(n: int = 260, start: dt.date = dt.date(2024, 1, 1)) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range(n)]


def _synth_datasets():
    """3 只指数：000001 为轴，000300 缺前两天，HSI 多一天轴外日期。

    同时故意放入负值、零值、并列、None；末尾 PE 分母骤降到 1 仍保留，
    PS 在轴末日无有效计入而保留到自己的实际末日 2024-09-15。
    """
    days = _days()
    a_dates = list(days)
    a_values = {
        "PE": [([5.0, 10.0, -20.0, -5.0][i % 4]) if i % 23 != 17 else None
               for i in range(len(a_dates))],
        "PB": [10.0 + 5.0 * math.sin(2 * math.pi * i / 17.0) for i in range(len(a_dates))],
        "PS": [float((i * 7) % 13) - 3.0 for i in range(len(a_dates))],
    }
    a_values["PE"][-1] = 5.0
    a_values["PS"][-1] = 6.0
    a_values["PS"][-2] = 6.0
    a_values["PS"][-1] = None  # PS 在轴末日没有计入样本：保留到 09-15，不裁不齐

    b_dates = list(days[2:])
    b_values = {
        "PE": [float((i * 5) % 11) - 2.0 if i % 19 != 0 else None
               for i in range(len(b_dates))],
        "PB": [2.0 + 1.5 * math.sin(i / 5.0 + 0.7) for i in range(len(b_dates))],
        "PS": [float((i * 3) % 7) + 0.5 for i in range(len(b_dates))],
    }
    b_values["PE"][-1] = None
    b_values["PS"][-1] = None
    b_values["PS"][-2] = None

    c_dates = list(days[1:]) + [days[-1] + dt.timedelta(days=1)]
    c_values = {
        "PE": [float(i % 5) if i % 29 != 4 else None for i in range(len(c_dates))],
        "PB": [-float(i % 7) - 1.0 for i in range(len(c_dates))],
        "PS": [3.0 if i % 2 == 0 else -1.0 for i in range(len(c_dates))],
    }
    c_values["PE"][len(c_dates) - 2] = None
    c_values["PS"][len(c_dates) - 2] = None
    c_values["PS"][len(c_dates) - 3] = None

    infos = [
        SimpleNamespace(area="cn", code="000001", name="上证指数"),
        SimpleNamespace(area="cn", code="000300", name="沪深300"),
        SimpleNamespace(area="hk", code="HSI", name="恒生指数"),
    ]
    # pcts / masks 故意给错值：build_inputs 必须忽略它们、只冻结原始 values。
    fake_pcts = [{m: [0.999] * len(d) for m in DO.METRICS}
                 for d in (a_dates, b_dates, c_dates)]
    fake_masks = [{m: [False] * len(d) for m in DO.METRICS}
                  for d in (a_dates, b_dates, c_dates)]
    datasets = [
        (infos[0], a_dates, fake_pcts[0], fake_masks[0], a_values),
        (infos[1], b_dates, fake_pcts[1], fake_masks[1], b_values),
        (infos[2], c_dates, fake_pcts[2], fake_masks[2], c_values),
    ]
    return infos, datasets


def _synth_inputs(**kwargs):
    infos, datasets = _synth_datasets()
    return DO.build_inputs(datasets, axis_source="000001", universe=infos,
                           failures=[], **kwargs)


def _ref_expanding(values, window=100):
    """测试内朴素 O(n²) 参考：直接维护排序后的估值键列表。"""
    out = []
    ordered = []
    for day, value in enumerate(values):
        if value is None or float(value) == 0.0:
            out.append(None)
            continue
        x = float(value)
        key = (x < 0.0, x)
        ordered.append(key)
        ordered.sort()
        n = len(ordered)
        if n < window:
            out.append(None)
            continue
        lo = sum(1 for k in ordered if k < key)
        hi = sum(1 for k in ordered if k <= key)
        rank = (lo + 1 + hi) / 2.0
        out.append((rank - 1.0) / (n - 1.0))
    return out


def _ref_history(inputs):
    """测试内独立参考实现，返回 (全指标较晚末日, end_by_metric, history)。"""
    axis = inputs["date_axis"]
    axis_pos = {d: i for i, d in enumerate(axis)}
    hist = {}
    ends = {}
    area_names = sorted({str(ix["area"]) for ix in inputs["indices"]})
    for metric in DO.METRICS:
        counts = [[0, 0, 0, 0, 0] for _ in axis]
        samples = [[] for _ in axis]
        area_counts = [{a: 0 for a in area_names} for _ in axis]
        for ix in inputs["indices"]:
            vals = ix["values"][metric]
            pcts = _ref_expanding(vals)
            seen_lo = seen_hi = False
            gate = [False] * len(pcts)
            for i, p in enumerate(pcts):
                if p is None:
                    continue
                if p <= 0.20:
                    seen_lo = True
                if p > 0.80:
                    seen_hi = True
                gate[i] = (i >= 99) and seen_lo and seen_hi
            for d, p, ok, raw in zip(ix["dates"], pcts, gate, vals):
                if p is None or not ok:
                    continue
                j = axis_pos.get(d)
                if j is None:
                    continue
                x = p * 100.0
                z = 1 if x <= 20 else 2 if x <= 35 else 3 if x <= 65 else 4 if x <= 80 else 5
                counts[j][z - 1] += 1
                samples[j].append(float(raw))
                area_counts[j][str(ix["area"])] += 1
        rows = []
        for j, arr in enumerate(counts):
            denom = sum(arr)
            if denom <= 0:
                continue
            xs = sorted(samples[j], key=lambda x: (x < 0.0, x))
            rows.append({"date": axis[j], "denom": denom, "zones": list(arr),
                         "area_counts": {a: area_counts[j][a] for a in area_names},
                         "areas": [a for a in area_names if area_counts[j][a] > 0],
                         "median": xs[(len(xs) - 1) // 2], "median_pct": None})
        hist[metric] = rows
        ends[metric] = rows[-1]["date"] if rows else ""
    final_end = max((d for d in ends.values() if d), default="")
    # 中位历史分位：仅在默认图有效序列上做扩张（<=统计日、A/H真实开市且双方计入>0）。
    import valuation_window as _vw_ref
    _obs = {}
    for _ix in inputs["indices"]:
        if (_ix.get("area"), _ix.get("code")) == ("cn", "000001"):
            _obs[_ix["area"]] = {"code": _ix.get("code"), "name": _ix.get("name"),
                                  "dates": list(_ix.get("dates") or [])}
    # 基准观测是进程级全局状态：测试注入后必须恢复，避免污染后续日期门槛测试。
    _old_bench = dict(getattr(_vw_ref, "_BENCHMARK_OPEN", {}))
    try:
        _vw_ref.register_benchmark_open(_obs)
        assert "hk" not in _vw_ref._BENCHMARK_OPEN
        _stats = DO._stats_days_from_history(hist)
        for _metric in DO.METRICS:
            _rows = hist[_metric]
            _sd = (_stats.get("stats_day_by_metric") or {}).get(_metric)
            _selected = []
            if _sd:
                for _r in _rows:
                    _ac = _r.get("area_counts") or {}
                    if (str(_r.get("date") or "") <= _sd
                            and int(_ac.get("cn") or 0) > 0 and int(_ac.get("hk") or 0) > 0
                            and _vw_ref.market_open("cn", _r["date"]) is True
                            and _vw_ref.market_open("hk", _r["date"]) is True):
                        _selected.append(_r)
            _mp = _ref_expanding([r["median"] for r in _selected])
            for _r in _rows:
                _r["median_pct"] = None
            for _r, _p in zip(_selected, _mp):
                _r["median_pct"] = _p
    finally:
        if hasattr(_vw_ref, "_BENCHMARK_OPEN"):
            _vw_ref._BENCHMARK_OPEN.clear()
            _vw_ref._BENCHMARK_OPEN.update(_old_bench)
    return final_end, ends, hist


def _history_manifest(result):
    return {"feature": "功能一", "date": result["date"], "history": result["history"]}


def _number_manifest(inputs, result):
    """按冻结输入/独立结果构造与生产 number_manifest 同形的测试清单。"""
    metrics = {}
    for metric in DO.METRICS:
        rows = result["history"][metric]
        if not rows:
            metrics[metric] = {"date": None, "counts": [], "denom": 0, "zones": [],
                               "median": None, "median_pct": None}
            continue
        last = rows[-1]
        denom = last["denom"]
        metrics[metric] = {
            "date": last["date"],
            "counts": list(last["zones"]),
            "denom": denom,
            "zones": [round(z / denom, 6) for z in last["zones"]],
            "median": last["median"],
            "median_pct": last["median_pct"],
        }
    latest = result.get("latest") or {}
    indices = []
    for ix in inputs["indices"]:
        key = f"{ix['area']}:{ix['code']}"
        recs = {}
        for m, rec in (latest.get(key) or {}).items():
            recs[m] = {"date": rec["date"], "pct": round(rec["pct"], 6),
                       "zone": rec["zone"]}
        indices.append({"area": ix["area"], "code": ix["code"],
                        "name": ix.get("name", ""), "metrics": recs})
    return {"feature": "功能一", "date": result["date"],
            "end_by_metric": result["end_by_metric"], "metrics": metrics,
            "indices": indices}


def _check_by_id(result, cid):
    return next(c for c in result["checks"] if c["id"] == cid)


# ------------------------------------------------------------------ 独立原语

@pytest.mark.parametrize("backend", BACKENDS)
def test_v464_expanding_percentile_order_ties_warmup_missing(backend):
    # PC估值排序：5 < 10 < -20 < -5（负值不删、排后面）；窗口=3 仅测通用算法语义。
    assert DO.expanding_percentiles_missing([5.0, 10.0, -20.0, -5.0, 5.0],
                                            window=3, backend=backend) == [
        None, None, 1.0, 1.0, 0.125]
    # 暖机按累计有效观测计：前两日缺失且总有效仅 2 个，不足 window=3 → 全无分位。
    assert DO.expanding_percentiles_missing([None, None, 5.0, 6.0],
                                            window=3, backend=backend) == [
        None, None, None, None]
    # 并列取平均秩：(1.5-1)/(2-1)=0.5；(2-1)/(3-1)=0.5
    assert DO.expanding_percentiles_missing([5.0, 5.0, 5.0],
                                            window=2, backend=backend) == [
        None, 0.5, 0.5]
    # 扩张窗口不是滚动窗口：重复值仍与更早历史一起排；零值按缺失不参与。
    expanded = DO.expanding_percentiles_missing([1.0, 2.0, 3.0, 1.0],
                                                window=3, backend=backend)
    assert expanded[-1] == pytest.approx(1 / 6)
    assert DO.expanding_percentiles_missing([0.0, 1.0, 2.0, 0.0],
                                            window=3, backend=backend) == [
        None, None, None, None]
    # 长序列与朴素参考逐点一致（含负值、并列、缺失）。
    vals = [None if i % 17 == 8 else float((i * 7) % 13 - 5) for i in range(145)]
    ref = _ref_expanding(vals, 100)
    got = DO.expanding_percentiles_missing(vals, backend=backend)
    assert len(got) == len(ref)
    for a, b in zip(got, ref):
        if a is None or b is None:
            assert a is None and b is None
        else:
            assert a == pytest.approx(b, abs=1e-15)


@pytest.mark.parametrize("backend", BACKENDS)
def test_v464_expanding_rejects_nan_and_zero_is_missing(backend):
    with pytest.raises(ValueError):
        DO.expanding_percentiles_missing([1.0, float("nan")], backend=backend)
    with pytest.raises(ValueError):
        DO.expanding_percentiles_missing([1.0, float("inf")], backend=backend)
    # 零值按缺失，不进入排序、不填充；负值仍为有效观测。
    got = DO.expanding_percentiles_missing([0.0, None, 1.0, 2.0, 0.0],
                                           window=2, backend=backend)
    assert got == [None, None, None, 1.0, None]
    assert DO.expanding_percentiles_missing([0.0, 2.0, 1.0],
                                            window=2, backend=backend)[1] is None


def test_v464_gate_and_zone_boundaries():
    # 0.20 触发 low（<=）；0.80 不触发 high（必须严格 >）；
    # None 日不更新也不输出 True；一旦 low+high 都见过不再重置。
    pcts = [0.20, 0.50, 0.80, None, 0.81, 0.10]
    assert DO.zone_gate_mask(pcts, warmup=2) == [
        False, False, False, False, True, True]
    assert DO.zone_gate_mask([0.19, 0.81], warmup=2) == [False, True]
    # 仅高或仅低不分区
    assert DO.zone_gate_mask([0.9, 0.9, 0.9], warmup=1) == [False, False, False]
    assert DO.zone_gate_mask([0.1, 0.1, 0.1], warmup=1) == [False, False, False]

    assert [DO.zone_index(p) for p in (0.0, 0.20, 0.2000000001, 0.35, 0.65,
                                       0.80, 0.8000000001, 1.0)] == [1, 1, 2, 2, 3, 4, 5, 5]
    for bad in (None, float("nan"), -0.01, 1.01):
        with pytest.raises(ValueError):
            DO.zone_index(bad)


def test_v464_valuation_median_order_even_lower_middle():
    assert DO.valuation_median([5.0, 10.0, -20.0, -5.0]) == 10.0
    assert DO.valuation_median([5.0, 7.0, 10.0, -20.0, -5.0]) == 10.0
    assert DO.valuation_median([-5.0, -20.0]) == -20.0
    assert DO.valuation_median([0.0, 5.0]) == 5.0  # 零值缺失
    assert DO.valuation_median([0.0, None]) is None
    assert DO.valuation_median([5.0, -1.0]) == 5.0  # 非负在前，不是自然升序取 -1
    assert DO.valuation_median([]) is None
    assert DO.valuation_median([None, None]) is None


def test_v464_tail_policy_is_keep_all_actual_dates():
    rows = [{"date": f"2024-01-{i:02d}", "denom": den}
            for i, den in enumerate([10, 10, 10, 10, 10, 10, 1], start=1)]
    kept, removed = DO.trim_incomplete_tail(rows)
    assert kept == rows and removed == []
    params = DO.default_params("000001")
    assert params["tail_policy"] == DO.TAIL_POLICY == "keep_all_actual_dates"
    assert params["final_alignment"] == "none"
    assert "trim" not in params
    assert "threshold" not in params and "lookback" not in params
    assert not hasattr(DO, "TRIM_THRESHOLD")
    with pytest.raises(TypeError):
        DO.trim_incomplete_tail(rows, threshold=0.95)


# ------------------------------------------------------------------ build / 冻结输入

def test_v464_build_inputs_freezes_raw_values_and_contract(tmp_path):
    infos, datasets = _synth_datasets()
    failed_info = SimpleNamespace(area="cn", code="999999", name="失败样本")
    failures = [{"area": "cn", "code": "999999", "name": "失败样本", "reason": "no data"}]
    dates_axis = {d for d in (datasets[0][1])}
    inputs = DO.build_inputs(
        datasets, axis_source="000001", date_axis=dates_axis,
        universe=list(infos) + [failed_info], failures=failures,
        final_end="2024-09-16",
        end_by_metric={"PE": "2024-09-16", "PB": "2024-09-16", "PS": "2024-09-15"},
        meta={"total": 4, "loaded": 3})

    assert inputs["schema"] == DO.SCHEMA == "iia-distribution-oracle-inputs/1"
    assert inputs["axis_source"] == "000001"
    p = inputs["params"]
    assert p["window"] == 100
    assert p["gate"] == {"rule": "seen_le_low_and_gt_high", "low": 0.20,
                         "high": 0.80, "warmup": 100}
    assert p["zone_bins_pct"] == [20.0, 35.0, 65.0, 80.0]
    assert p["zones"] == ["低估", "次低", "中", "次高", "高估"]
    assert p["median"] == {"order": "nonnegative_first_negative_last", "even": "lower_middle"}
    assert "trim" not in p and "threshold" not in p and "lookback" not in p
    assert p["tail_policy"] == "keep_all_actual_dates"
    assert p["final_alignment"] == "none"
    assert p["market_scope"] == "global_merged_all_areas"
    assert p["date_axis_policy"] == "single_common_axis_cn_primary"
    assert p["axis_source"] == "000001" and p["equal_weight"] is True

    assert len(inputs["indices"]) == 3
    first = inputs["indices"][0]
    assert (first["area"], first["code"], first["name"]) == ("cn", "000001", "上证指数")
    assert first["dates"] == [d.isoformat() for d in datasets[0][1]]
    assert inputs["date_axis"] == first["dates"]
    # 原始值不因 pcts/masks 假值而改变；零值按缺失冻结为 null，负值仍保留。
    expected_values = {m: [None if v == 0.0 else v for v in datasets[0][4][m]]
                       for m in DO.METRICS}
    assert first["values"] == expected_values
    assert 0.0 in datasets[0][4]["PS"] and 0.0 not in first["values"]["PS"]
    assert first["values"]["PE"][0] == 5.0 and None in first["values"]["PE"]
    assert -20.0 in first["values"]["PE"]
    assert inputs["indices"][2]["dates"][-1] == "2024-09-17"  # 轴外日期仍保留在指数日期中
    assert "history" not in inputs and "history_manifest" not in inputs

    assert inputs["universe"]["total"] == 4 and inputs["universe"]["loaded"] == 3
    assert len(inputs["universe"]["codes"]) == 4
    assert inputs["universe"]["failures"] == failures
    assert inputs["production"]["final_end"] == "2024-09-16"
    assert inputs["production"]["end_by_metric"] == {
        "PE": "2024-09-16", "PB": "2024-09-16", "PS": "2024-09-15"}
    assert "partial_dates" not in inputs["production"]
    assert inputs["production"]["meta"] == {"total": 4, "loaded": 3}
    stats = DO.validate_inputs(inputs)
    assert stats["indices"] == 3 and stats["points"] == 2334
    assert stats["valid_points"] == 2200 and stats["missing_points"] == 134
    # 旧 v122 尾部裁剪参数不再被接受，防止静默带入旧口径。
    with pytest.raises(DO.OracleInputError):
        DO.build_inputs(datasets, axis_source="000001", params={"trim": {"lookback": 5}})

    # date_axis 与 axis_source 推导不一致 -> 拒绝，防止冻结错轴。
    with pytest.raises(DO.OracleInputError):
        DO.build_inputs(datasets, axis_source="000001", date_axis=datasets[0][1][:-1])
    # 重复指数/长度不齐等不合法输入拒绝。
    with pytest.raises(DO.OracleInputError):
        DO.build_inputs([datasets[0], datasets[0]], axis_source="000001")

    # gzip 冻结往返
    pth = tmp_path / "distribution_oracle_inputs.json.gz"
    DO.write_inputs(pth, inputs)
    assert pth.read_bytes()[:2] == b"\x1f\x8b"
    assert DO.load_inputs(pth) == inputs
    # 也支持纯 JSON
    pth2 = tmp_path / "directory_oracle_inputs.json"
    DO.write_inputs(pth2, inputs)
    assert DO.load_inputs(pth2) == inputs


def test_v464_build_inputs_union_axis_sources():
    days = [dt.date(2024, 1, 1), dt.date(2024, 1, 2), dt.date(2024, 1, 3)]
    a = {"area": "cn", "code": "000300", "name": "A", "dates": days[:2],
         "values": {"PE": [1.0, 2.0], "PB": [1.0, 2.0], "PS": [1.0, 2.0]}}
    b = {"area": "cn", "code": "000905", "name": "B", "dates": days[1:],
         "values": {"PE": [3.0, 4.0], "PB": [3.0, 4.0], "PS": [3.0, 4.0]}}
    inp = DO.build_inputs([a, b], axis_source="cn_union")
    assert inp["date_axis"] == ["2024-01-01", "2024-01-02", "2024-01-03"]
    assert inp["params"]["axis_source"] == "cn_union"
    DO.validate_inputs(inp)
    # 没有 cn:000001 却声称 000001 轴 -> 拒绝
    with pytest.raises(DO.OracleInputError):
        DO.build_inputs([a, b], axis_source="000001")


# ------------------------------------------------------------------ 端到端小数据

def test_v464_recompute_matches_bruteforce_reference_and_preserves_each_tail():
    inputs = _synth_inputs()
    r_py = DO.recompute(inputs, backend="python", include_latest=True)
    r_np = (DO.recompute(inputs, backend="numpy", include_latest=True)
            if HAS_NUMPY else r_py)

    final_end, ref_ends, ref_hist = _ref_history(inputs)
    assert r_np["date"] == final_end == "2024-09-16"
    assert r_np["end_by_metric"] == ref_ends == {
        "PE": "2024-09-16", "PB": "2024-09-16", "PS": "2024-09-15"}
    assert r_np["end_by_metric"] == r_py["end_by_metric"]
    assert r_np["history"] == ref_hist
    assert r_np["history"] == r_py["history"]
    assert r_np["latest"] == r_py["latest"]
    assert "partial_dates" not in r_np and "partial_dates_union" not in r_np
    # 尾日 PE 分母仅1、PB正常3、PS自行停在9-15：全部保留，绝不删日也不把PS拖到9-16。
    assert r_np["history"]["PE"][-1]["date"] == "2024-09-16"
    assert r_np["history"]["PE"][-1]["denom"] == 1
    assert r_np["history"]["PB"][-1]["denom"] == 3
    assert r_np["history"]["PS"][-1]["date"] == "2024-09-15"

    cov = r_np["coverage"]
    assert cov["backend"] == ("numpy" if HAS_NUMPY else "python")
    assert cov["rows_total"] == 462
    assert cov["rows_by_metric"] == {"PE": 155, "PB": 155, "PS": 152}
    assert cov["input_points"] == 2334 and cov["valid_points"] == 2200
    assert cov["market_scope"] == "global_merged_all_areas"
    assert cov["areas"] == ["cn", "hk"]
    assert cov["multi_area_days"]["PE"] > 0 and cov["multi_area_days"]["PB"] > 0
    # 每指标保留全部实际末尾的硬性质
    for metric in DO.METRICS:
        rows = r_np["history"][metric]
        assert rows and rows[-1]["date"] == ref_ends[metric]
        assert all(a["date"] < b["date"] for a, b in zip(rows, rows[1:]))
        assert all(sum(r["zones"]) == r["denom"] and len(r["zones"]) == 5 for r in rows)
        # 新口径：中位分位只在默认图有效序列上扩张。合成日历含大量周末/休市日，
        # PE/PS 的有效默认序列不足100个，故为空；PB 有值；末日若在统计日之后一律空。
        if metric == "PB":
            assert any(r["median_pct"] is not None for r in rows)
        else:
            assert all(r["median_pct"] is None for r in rows)
        assert rows[-1]["median_pct"] is None
    # 最新快照：逐指标各取自己的实际末日，且只记录 gate 通过的指数/指标
    latest = r_np["latest"]
    assert "cn:000001" in latest and "PE" in latest["cn:000001"]
    assert latest["cn:000001"]["PE"]["date"] == final_end
    assert latest["cn:000001"]["PS"]["date"] == "2024-09-15"
    assert 1 <= latest["cn:000001"]["PE"]["zone"] <= 5
    assert DO.recompute_history(inputs, backend="python") == ref_hist


def test_v464_auto_backend_falls_back_to_python_without_numpy(monkeypatch):
    inputs = _synth_inputs()
    expected = DO.recompute(inputs, backend="python")
    monkeypatch.setattr(DO, "_np", None)
    assert DO._pick_backend("auto") == "python"
    got = DO.recompute(inputs)
    assert got["history"] == expected["history"]
    assert got["end_by_metric"] == expected["end_by_metric"]
    assert got["coverage"]["backend"] == "python"


# ------------------------------------------------------------------ verify / 篡改检测

def test_v464_verify_ok_and_history_number_manifest_checks():
    inputs = _synth_inputs()
    result = DO.recompute(inputs, include_latest=True)
    hm = _history_manifest(result)
    nm = _number_manifest(inputs, result)
    res = DO.verify_distribution(inputs, hm, nm)
    assert res["ok"] is True and res["bad_count"] == 0 and res["bad"] == []
    assert res["final_end"] == result["date"] == "2024-09-16"
    cov = res["coverage"]
    expected_rows = sum(len(result["history"][m]) for m in DO.METRICS)
    assert cov["rows_total"] == expected_rows
    assert cov["history_rows_compared"] == expected_rows
    assert cov["latest_metrics_compared"] == 3
    assert cov["latest_indices_compared"] == cov["latest_indices_expected"] > 0
    for cid in ("inputs.valid", "recompute", "history.PE", "history.PB", "history.PS",
                "scope.single_global_pool", "production.tail_policy",
                "history.tail_preserved", "number_manifest.date", "number_manifest.ends",
                "number_manifest.latest", "number_manifest.indices"):
        assert _check_by_id(res, cid)["ok"] is True
    assert cov["end_by_metric"] == result["end_by_metric"] == {
        "PE": "2024-09-16", "PB": "2024-09-16", "PS": "2024-09-15"}
    assert res["max_abs_diff_by_field"]["history.median"] == 0.0
    assert res["max_abs_diff_by_field"]["history.median_pct"] == 0.0
    assert res["max_abs_diff"] <= 1e-6

    # number_manifest 可选：不传时仍核对全历史并 ok。
    res_no_nm = DO.verify_distribution(inputs, {"history": result["history"]})
    assert res_no_nm["ok"] is True and res_no_nm["bad_count"] == 0
    assert res_no_nm["coverage"]["history_rows_compared"] == expected_rows
    # 路径入参 + 纯 Python 后端也应通过
    assert DO.verify_distribution(inputs, hm, nm, backend="python")["ok"] is True


def test_v464_verify_detects_history_tampering():
    inputs = _synth_inputs()
    result = DO.recompute(inputs, include_latest=True)
    hm = _history_manifest(result)
    nm = _number_manifest(inputs, result)
    assert DO.verify_distribution(inputs, hm, nm)["ok"] is True

    def mutate_and_verify(mutator, bad_check_id=None, must_contain=None):
        h2 = copy.deepcopy(hm)
        mutator(h2)
        out = DO.verify_distribution(inputs, h2, nm)
        assert out["ok"] is False and out["bad_count"] > 0
        if bad_check_id:
            assert _check_by_id(out, bad_check_id)["ok"] is False
        if must_contain:
            assert any(must_contain in x for x in out["bad"]), out["bad"][:5]
        return out

    def denom_bad(h):
        h["history"]["PE"][5]["denom"] += 1

    def zones_bad(h):
        h["history"]["PB"][3]["zones"][0] += 1

    def median_bad(h):
        h["history"]["PE"][5]["median"] += 1e-6

    def median_pct_bad(h):
        row = next(r for r in h["history"]["PB"] if r["median_pct"] is not None)
        row["median_pct"] += 1e-6

    def drop_row(h):
        h["history"]["PS"].pop()

    def date_bad(h):
        row = h["history"]["PB"][10]
        row["date"] = "1999-01-01"

    mutate_and_verify(denom_bad, "history.PE", "denom")
    mutate_and_verify(zones_bad, "history.PB", "zones")
    mutate_and_verify(median_bad, "history.PE", "median")
    mutate_and_verify(median_pct_bad, "history.PB", "median_pct")
    mutate_and_verify(drop_row, "history.PS")
    mutate_and_verify(date_bad, "history.PB")

    # history_manifest 顶层 date 不一致
    h3 = copy.deepcopy(hm)
    h3["date"] = "2024-09-13"
    out = DO.verify_distribution(inputs, h3, nm)
    assert out["ok"] is False and _check_by_id(out, "history.date")["ok"] is False

    # 停用旧 95% 尾部启发式后，暗删任一指标尾日/把三指标强行对齐均须失败。
    h_trim = copy.deepcopy(hm)
    h_trim["history"]["PE"].pop()
    out = DO.verify_distribution(inputs, h_trim, nm)
    assert out["ok"] is False
    assert _check_by_id(out, "history.tail_preserved")["ok"] is False
    assert _check_by_id(out, "history.PE")["ok"] is False

    # 不是分市场多套：把历史改成按市场分桶（哪怕数值来自同一重算）必须失败。
    h_market = copy.deepcopy(hm)
    h_market["history"] = {"cn": hm["history"], "hk": {}}
    out = DO.verify_distribution(inputs, h_market, nm)
    assert out["ok"] is False
    assert _check_by_id(out, "scope.single_global_pool")["ok"] is False


def test_v464_verify_detects_number_manifest_tampering():
    inputs = _synth_inputs()
    result = DO.recompute(inputs, include_latest=True)
    hm = _history_manifest(result)
    nm = _number_manifest(inputs, result)
    assert DO.verify_distribution(inputs, hm, nm)["ok"] is True

    # 最新占比（6 位小数）被改
    nm1 = copy.deepcopy(nm)
    nm1["metrics"]["PE"]["zones"][0] += 1e-5
    out = DO.verify_distribution(inputs, hm, nm1)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.latest")["ok"] is False

    # 最新 denom 被改
    nm2 = copy.deepcopy(nm)
    nm2["metrics"]["PB"]["denom"] += 1
    out = DO.verify_distribution(inputs, hm, nm2)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.latest")["ok"] is False

    # manifest 原始只数被改（占比不变）也必须检出
    nm2c = copy.deepcopy(nm)
    nm2c["metrics"]["PB"]["counts"][0] += 1
    out = DO.verify_distribution(inputs, hm, nm2c)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.latest")["ok"] is False

    # 三指标末尾映射被篡改
    nm2e = copy.deepcopy(nm)
    nm2e["end_by_metric"]["PS"] = nm2e["date"]
    out = DO.verify_distribution(inputs, hm, nm2e)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.ends")["ok"] is False

    # 最新逐指数 pct 被改
    nm3 = copy.deepcopy(nm)
    item = next(it for it in nm3["indices"] if it["metrics"])
    metric = next(iter(item["metrics"]))
    item["metrics"][metric]["pct"] += 1e-4
    out = DO.verify_distribution(inputs, hm, nm3)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.indices")["ok"] is False

    # 最新 zone 被改
    nm4 = copy.deepcopy(nm)
    item = next(it for it in nm4["indices"] if it["metrics"])
    metric = next(iter(item["metrics"]))
    item["metrics"][metric]["zone"] = 5 if item["metrics"][metric]["zone"] != 5 else 1
    out = DO.verify_distribution(inputs, hm, nm4)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.indices")["ok"] is False

    # date 不一致
    nm5 = copy.deepcopy(nm)
    nm5["date"] = "2024-09-13"
    out = DO.verify_distribution(inputs, hm, nm5)
    assert out["ok"] is False and _check_by_id(out, "number_manifest.date")["ok"] is False


def test_v464_verify_detects_inputs_tampering_and_validation():
    inputs = _synth_inputs()
    result = DO.recompute(inputs, include_latest=True)
    hm = _history_manifest(result)
    nm = _number_manifest(inputs, result)
    assert DO.verify_distribution(inputs, hm, nm)["ok"] is True

    # 改 params（window / gate / zone bins / 新口径字段）-> 输入校验拒绝
    for mutator, word in (
        (lambda p: p.__setitem__("window", 99), "window"),
        (lambda p: p["gate"].__setitem__("high", 0.81), "high"),
        (lambda p: p["zone_bins_pct"].__setitem__(0, 19.0), "zone_bins_pct"),
        (lambda p: p.__setitem__("tail_policy", "trim_incomplete_tail"), "tail_policy"),
        (lambda p: p.__setitem__("final_alignment", "min_metric_last_date"), "final_alignment"),
        (lambda p: p.__setitem__("market_scope", "per_market"), "market_scope"),
        (lambda p: p.__setitem__("trim", {"lookback": 5, "threshold": 0.95}), "trim"),
    ):
        bad = copy.deepcopy(inputs)
        mutator(bad["params"])
        out = DO.verify_distribution(bad, hm, nm)
        assert out["ok"] is False and _check_by_id(out, "inputs.valid")["ok"] is False
        assert any(word in x for x in out["bad"]), out["bad"]

    # 改 date_axis -> 校验拒绝
    bad_axis = copy.deepcopy(inputs)
    bad_axis["date_axis"] = bad_axis["date_axis"][:-1]
    out = DO.verify_distribution(bad_axis, hm, nm)
    assert out["ok"] is False and _check_by_id(out, "inputs.valid")["ok"] is False

    # 原始观测被改（保持结构合法）-> 重算与旧 manifest 不一致
    bad_raw = copy.deepcopy(inputs)
    pe = bad_raw["indices"][0]["values"]["PE"]
    bad_raw["indices"][0]["values"]["PE"] = [
        None if v is None else -1000.0 - i for i, v in enumerate(pe)]
    out = DO.verify_distribution(bad_raw, hm, nm)
    assert out["ok"] is False and out["bad_count"] > 0
    assert any(c["id"].startswith("history.") and not c["ok"] for c in out["checks"])

    # 结构非法：None 被改成 NaN / bool、缺指标、日期非递增
    bad_nan = copy.deepcopy(inputs)
    bad_nan["indices"][0]["values"]["PE"][0] = float("nan")
    assert DO.verify_distribution(bad_nan, hm, nm)["ok"] is False
    bad_bool = copy.deepcopy(inputs)
    bad_bool["indices"][0]["values"]["PE"][0] = True
    assert DO.verify_distribution(bad_bool, hm, nm)["ok"] is False
    bad_len = copy.deepcopy(inputs)
    bad_len["indices"][0]["values"]["PE"].pop()
    assert DO.verify_distribution(bad_len, hm, nm)["ok"] is False


# ------------------------------------------------------------------ 真实仓库回归（无缓存环境自动 skip）

def _read_json_gz(path: pathlib.Path):
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def test_v464_real_cache_20261220_matches_history_and_number_manifest():
    # 取与当前 VERSION 同一代码版本的最新真实报告；旧版本报告按当时规则生成，
    # 不能用新暖机规则去反验旧冻结清单。CI/瘦身环境没有报告时跳过。
    report = None
    version = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    for candidate in sorted((REPO / "reports_distribution").glob("*/"), reverse=True):
        info_path = REPO / "reports_screen" / candidate.name / "build_info.json"
        if not ((candidate / "history_manifest.json").is_file()
                and (candidate / "number_manifest.json").is_file()
                and info_path.is_file()):
            continue
        try:
            info = json.loads(info_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if str(info.get("version") or "") == version:
            report = candidate
            break
    if report is None:
        pytest.skip("缺少与当前 VERSION 同版的真实 reports_distribution 清单（瘦身/CI 环境）")
    hm_path = report / "history_manifest.json"
    nm_path = report / "number_manifest.json"
    if not hm_path.is_file() or not nm_path.is_file():
        pytest.skip("缺少与当前 VERSION 同版的真实 reports_distribution 清单（瘦身/CI 环境）")
    try:
        import index_universe
        import contracts
        universe = index_universe.get_universe()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"真实指数池/缓存不可用：{type(exc).__name__}: {exc}")

    datasets = []
    for info in universe.items:
        raw_launch = str(getattr(info, "launch_date", "") or "")[:10]
        try:
            launch = dt.date.fromisoformat(raw_launch)
        except ValueError:
            launch = None
        # distribution.load_one 的口径：launch<2000 的指数走 raw_fundamental（含 1992 起），
        # 其余走 fundamental；两者都按 contracts.normalize_daily 规整（0 估值->None）。
        kind = "raw_fundamental" if launch is not None and launch < dt.date(2000, 1, 1) \
            else "fundamental"
        fname = info.code.replace("/", "_").replace(".", "_dot_") + ".json"
        cache_path = REPO / "cache" / kind / info.area / fname
        if not cache_path.is_file():
            pytest.skip(f"缺少真实缓存 {cache_path.relative_to(REPO)}")
        obj = _read_json_gz(cache_path)
        daily = contracts.normalize_daily(obj.get("data") or [], code=info.code)
        dates = [p.date for p in daily]
        values = {"PE": [getattr(p, "pe", None) for p in daily],
                  "PB": [getattr(p, "pb", None) for p in daily],
                  "PS": [getattr(p, "ps", None) for p in daily]}
        datasets.append((info, dates, None, None, values))

    inputs = DO.build_inputs(datasets, axis_source=DO.AXIS_SOURCE_VALID_VOTES, universe=universe.items,
                             failures=[])
    assert len(inputs["indices"]) == 557
    assert inputs["date_axis"][0] == "1992-03-09"  # valid_vote_union 轴从实际有效计票起
    hm = _read_json_gz(hm_path)
    nm = _read_json_gz(nm_path)
    # 三指标历史起点确含 1992 起
    assert hm["history"]["PE"][0]["date"] == "1992-05-19"
    assert hm["history"]["PB"][0]["date"] == "1992-03-09"
    assert hm["history"]["PS"][0]["date"] == "1994-08-31"

    t0 = time.perf_counter()
    res = DO.verify_distribution(inputs, hm, nm)
    elapsed = time.perf_counter() - t0
    assert res["ok"] is True, {"bad": res["bad"][:20],
                               "failed_checks": [c for c in res["checks"] if not c["ok"]]}
    assert res["bad_count"] == 0
    cov = res["coverage"]
    assert cov["indices"] == 557 and cov["metric_series"] == 1671
    assert cov["input_points"] > 4_500_000  # 缓存随时点增加数据点；不写死旧快照点数
    # 冻结输入中零值已按缺失规范化；以报告清单的逐日实际末端为准，不写死旧的裁剪后行数。
    assert cov["valid_points"] + cov["missing_points"] == cov["input_points"]
    assert cov["rows_by_metric"] == {m: len(hm["history"][m]) for m in DO.METRICS}
    assert cov["rows_total"] == sum(cov["rows_by_metric"].values())
    assert cov["history_rows_compared"] == cov["rows_total"]
    assert all(len(hm["history"][m]) > 0 for m in DO.METRICS)
    assert cov["latest_metrics_compared"] == 3
    assert cov["latest_indices_expected"] == cov["latest_indices_compared"] > 0
    assert res["final_end"] == hm["date"] == nm["date"] == max(
        v for v in hm["end_by_metric"].values() if v)
    assert cov["end_by_metric"] == hm["end_by_metric"] == nm["end_by_metric"]
    assert all(hm["history"][m][-1]["date"] == hm["end_by_metric"][m] for m in DO.METRICS)
    # 逐日数值逐位一致；最新占比/逐指数 pct 仅存在 6 位小数舍入差。
    fmax = res["max_abs_diff_by_field"]
    assert fmax["history.median"] == 0.0
    assert fmax["history.median_pct"] == 0.0
    assert fmax["number_manifest.median"] == 0.0
    # 最新原始行可能位于统计日之后，按新口径 median_pct 为 None，不产生数值差字段；
    # 默认图 main_metrics 的 median_pct 仍逐位核对。
    assert fmax.get("number_manifest.median_pct", 0.0) == 0.0
    assert fmax.get("number_manifest.main_median_pct", 0.0) == 0.0
    assert fmax["number_manifest.zones"] <= 1e-6
    assert fmax["number_manifest.indices.pct"] <= 1e-6
    assert res["max_abs_diff"] <= 1e-6
    assert elapsed < 60.0, f"verify oracle 用时 {elapsed:.2f}s 超过 60s 目标"
