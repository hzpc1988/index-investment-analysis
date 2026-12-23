# -*- coding: utf-8 -*-
"""相关性报告口径（口径规约 §13）。

钉子：
  · 水平值只报相关系数 r 与样本数，不产生任何参考区间字段；
  · 变化率区间按实际算法（标准化乘积序列自相关平方的启发式加权放大 +
    Fisher 变换）可复算，始终落在 [-1, 1]；
  · 报告只称「启发式自相关调整参考区间 / 95%参考区间 / 最大滞后阶」，
    不带旧方法名、显著性、置信区间、CI、NW 等字样；
  · 区间跨 0 只写「未显示稳定方向」。
"""
from __future__ import annotations

import datetime as dt
import inspect
import math
from types import SimpleNamespace

import pytest


def _daily(n: int = 420):
    rows = []
    start = dt.date(2020, 1, 1)
    cp = 100.0
    i = 0
    while len(rows) < n:
        d = start + dt.timedelta(days=i)
        i += 1
        if d.weekday() >= 5:
            continue
        k = len(rows)
        cp *= math.exp(0.003 * math.sin(k / 7.0) + 0.0005 * math.cos(k / 3.0))
        rows.append(SimpleNamespace(
            date=d,
            cp=cp,
            pe=12.0 + 2.0 * math.sin(k / 11.0) + 0.02 * k,
            pb=1.5 + 0.2 * math.sin(k / 13.0) + 0.01 * k,
            ps=2.0 + 0.3 * math.sin(k / 17.0) + 0.015 * k,
        ))
    return rows


def _cells():
    from stats.correlation import build_series, correlate
    dates, series = build_series(_daily())
    return correlate(dates, series)


def test_level_only_r_n_and_change_has_heuristic_reference_interval():
    from stats.correlation import CORR_MAX_LAGS

    cells = _cells()
    assert len(cells) == 24
    levels = [c for c in cells if c.measure == "水平值"]
    changes = [c for c in cells if c.measure == "变化率"]
    assert len(levels) == len(changes) == 12

    for c in levels:
        assert c.r is not None and c.n >= 3
        assert c.ref_low is None and c.ref_high is None and c.ref_scale is None
        assert c.max_lag == 0 and c.has_ref_interval is False
        assert "只报相关与样本数" in c.note

    for c in changes:
        assert c.r is not None and c.n >= 4
        assert c.max_lag == CORR_MAX_LAGS[c.freq]
        assert c.has_ref_interval is True
        assert -1.0 <= c.ref_low < c.r < c.ref_high <= 1.0
        assert c.ref_scale is not None and c.ref_scale > 0


def test_heuristic_scale_matches_documented_formula_and_pinned_value():
    from stats.correlation import fisher_interval, heuristic_autocorr_scale, pearson

    x = [math.sin(i / 2.3) + 0.03 * i for i in range(60)]
    y = [0.5 * math.sin(i / 2.3 + 0.4) + 0.4 * math.cos(i / 5.1) + 0.001 * i
         for i in range(60)]
    r = pearson(x, y)
    scale, dof = heuristic_autocorr_scale(x, y, 7)
    lo, hi = fisher_interval(r, scale)

    # 实现值（保留旧算法，只改名字/文案）；若被换成别的方法，这里会变。
    assert r == pytest.approx(0.5212547852687704, abs=1e-12)
    assert scale == pytest.approx(0.20018848820531518, abs=1e-12)
    assert dof == 57.0
    assert (lo, hi) == pytest.approx((0.1835933813953273, 0.7488902655135163), abs=1e-12)

    # 按规约文字独立复算：标准化乘积序列的滞后自相关平方 × 线性递减权重。
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((a - mx) ** 2 for a in x) / n)
    sy = math.sqrt(sum((b - my) ** 2 for b in y) / n)
    u = [((a - mx) / sx) * ((b - my) / sy) for a, b in zip(x, y)]
    mu = sum(u) / n
    u = [v - mu for v in u]
    var_u = sum(v * v for v in u) / n
    max_lag = max(1, min(7, n - 2))
    acc = 0.0
    for k in range(1, max_lag + 1):
        rho = (sum(u[i] * u[i - k] for i in range(k, n)) / n) / var_u
        acc += (1.0 - k / (max_lag + 1.0)) * rho * rho
    vif = 1.0 + 2.0 * acc
    manual_scale = math.sqrt(vif / (n - 3))
    z = math.atanh(r)
    manual_lo = math.tanh(z - 1.959963985 * manual_scale)
    manual_hi = math.tanh(z + 1.959963985 * manual_scale)
    assert scale == pytest.approx(manual_scale, abs=1e-12)
    assert (lo, hi) == pytest.approx((manual_lo, manual_hi), abs=1e-12)


def _sample_cells():
    from stats.correlation import CorrCell

    levels = [
        CorrCell(m, "水平值", "日", r=val, n=100 + i)
        for i, (m, val) in enumerate((("PE", 0.11), ("PB", 0.22), ("PS", 0.33)))
    ]
    changes = [
        CorrCell("PE", "变化率", "日", r=0.25, n=99,
                 ref_low=-0.2, ref_high=0.6, ref_scale=0.2, max_lag=252),
        CorrCell("PB", "变化率", "日", r=-0.5, n=99,
                 ref_low=-0.8, ref_high=-0.1, ref_scale=0.18, max_lag=252),
        CorrCell("PS", "变化率", "日", r=None, n=2, max_lag=252),
    ]
    return levels + changes


def test_render_correlation_uses_heuristic_reference_wording():
    import report as report_mod

    html = report_mod.render_correlation(report_mod.ReportData(corr_cells=_sample_cells()))

    # 如实称谓与备注
    assert "变化率口径的启发式自相关调整参考区间（95%）" in html
    assert "95%参考区间" in html
    assert "最大滞后阶" in html
    assert "启发式参考区间，不作统计推断" in html
    assert "区间跨 0 仅表示未显示稳定方向" in html
    assert "是（未显示稳定方向）" in html
    assert "水平值仅报相关系数 r 与样本数。" in html
    assert "0.250" in html and "+0.600" in html and "-0.200" in html

    # 水平值段只有 r 与样本数，没有任何区间/滞后阶表
    level_part = html.split("<h3>水平值</h3>", 1)[1].split("<h3>变化率</h3>", 1)[0]
    assert "参考区间" not in level_part
    assert "最大滞后阶" not in level_part
    assert "95%" not in level_part

    # 旧方法名/不实统计措辞不得出现在相关性输出里
    for bad in ("Newey", "newey", "HAC", "显著", "置信", "95%CI", "NW滞后",
                "NW", "标准误", "置信区间"):
        assert bad not in html, bad


def test_reference_interval_table_only_change_and_cross_zero_wording():
    from stats.correlation import reference_interval_table

    rows = reference_interval_table(_sample_cells())
    assert [r["倍数"] for r in rows] == ["PE", "PB", "PS"]
    keys = set(rows[0])
    assert {"最大滞后阶", "95%参考区间下", "95%参考区间上", "跨0"} <= keys
    assert not any(("CI" in k or "NW" in k or "显著" in k) for k in keys)
    assert rows[0]["跨0"] == "是（未显示稳定方向）"
    assert rows[1]["跨0"] == ""
    assert rows[2]["跨0"] == ""


def test_correlation_production_code_has_no_legacy_labels():
    from stats import correlation
    import report as report_mod

    corr_src = inspect.getsource(correlation)
    render_src = inspect.getsource(report_mod.render_correlation)
    for bad in ("Newey", "newey", "HAC", "显著性", "置信区间", "95%CI",
                "NW_LAGS", "NW滞后", "nw_lags", "ci_low", "ci_high",
                "fisher_ci", "significance_table"):
        assert bad not in corr_src, bad
        assert bad not in render_src, bad
