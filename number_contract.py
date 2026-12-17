#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""number_contract.py —— 数字口径注册表（三大功能的“数字身份证”）。

每个对外数字必须能回答四个问题：
  1. 单位是什么（% / 倍 / 元 / 亿元 / 天 / 笔 / 个）；
  2. 口径是什么（均值 / 中位 / 总和 / 资金流 / 时间加权 / 时点值）；
  3. 窗口是什么（全样本 / 首笔买入→期末 / 最新交易日 / 当日）；
  4. 来源与公式是什么（哪个字段、哪条公式、哪个文件）。

报告层不再自己裸写 f-string：新增字段先登记 `NumberSpec`，再通过
`format_number()` 输出。`number_audit.py` 与测试用同一张表做校验。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class NumberSpec:
    key: str
    feature: str
    label: str
    unit: str
    basis: str
    window: str
    formula: str
    source: str
    lo: float | None = None
    hi: float | None = None
    display: str = "{value}"


#: 只收录“会直接出现在报告里、错了会误导判断”的数字。
SPECS: tuple[NumberSpec, ...] = (
    # ---- 功能一：估值页头 / 持有期
    NumberSpec("f1.latest.pe", "功能一", "PE-TTM", "倍", "时点值", "最新交易日",
               "pe_ttm.mcw", "cache/fundamental", None, None, "{value:.2f} 倍"),
    NumberSpec("f1.latest.pb", "功能一", "PB-TTM", "倍", "时点值", "最新交易日",
               "pb.mcw", "cache/fundamental", None, None, "{value:.2f} 倍"),
    NumberSpec("f1.latest.ps", "功能一", "PS-TTM", "倍", "时点值", "最新交易日",
               "ps_ttm.mcw", "cache/fundamental", None, None, "{value:.2f} 倍"),
    NumberSpec("f1.latest.pct", "功能一", "估值分位", "%", "扩张窗口分位（0–100）", "最新交易日",
               "(rank-1)/(n-1)*100", "stats/percentile", 0, 100, "{value:.1f}%"),
    NumberSpec("f1.hold.win", "功能一", "胜率", "%", "样本比例", "持有 N 季",
               "wins/n", "stats_hold", 0, 100, "{value:.1f}%"),
    NumberSpec("f1.hold.ret_mean", "功能一", "收益率", "%", "累计简单收益均值", "持有 N 季",
               "mean(price_t+1/price_t-1)*100", "stats_hold", None, None, "{value:+.2f}%"),
    NumberSpec("f1.hold.ret_median", "功能一", "收益率中位", "%", "累计简单收益中位", "持有 N 季",
               "median(price_t+1/price_t-1)*100", "stats_hold", None, None, "{value:+.2f}%"),
    NumberSpec("f1.hold.plr_mean", "功能一", "盈亏比（均值）", "倍", "平均盈利/|平均亏损|", "持有 N 季",
               "mean(win)/|mean(loss)|", "stats_hold", 0, None, "{value:.2f}"),
    NumberSpec("f1.hold.plr_median", "功能一", "盈亏比（中位）", "倍", "盈利中位/|亏损中位|", "持有 N 季",
               "median(win)/|median(loss)|", "stats_hold", 0, None, "{value:.2f}"),
    NumberSpec("f1.hold.n_nominal", "功能一", "名义N", "笔", "交易日样本数", "持有 N 季",
               "count(sample_days)", "stats_hold", 0, None, "{value:d}"),
    NumberSpec("f1.hold.n_effective", "功能一", "有效N", "次", "不重叠持有期/年数", "持有 N 季",
               "span / hold_period", "stats_hold", 0, None, "{value:d}"),
    # ---- 功能一：回测
    NumberSpec("f1.bt.xirr", "功能一", "策略 XIRR", "%", "资金流 IRR（买入=追加、卖出=提现、期末清仓）",
               "首笔买入→期末", "XIRR(money_flows)", "stats/backtest", -99.99, 1000, "{value:+.2f}%"),
    NumberSpec("f1.bt.bh_same_start", "功能一", "买入持有（同起始累计）", "%", "一次性买入持有累计",
               "首笔买入→期末", "price_end/price_first_buy-1", "stats/backtest", -100, None, "{value:+.2f}%"),
    NumberSpec("f1.bt.bh_same_start_ann", "功能一", "买入持有（同起始年化）", "%", "时间加权年化",
               "首笔买入→期末", "(1+bh)^(365.25/days)-1", "report_backtest", -100, None, "{value:+.2f}%"),
    NumberSpec("f1.bt.invested", "功能一", "累计买入流水", "元", "毛流水，不是本金", "全回测期",
               "sum(buy_amount)", "stats/backtest", 0, None, "{value:.2f}"),
    NumberSpec("f1.bt.peak_net", "功能一", "峰值净投入", "元", "最低占用资金", "全回测期",
               "max(invested-recovered)", "stats/backtest", 0, None, "{value:.2f}"),
    NumberSpec("f1.bt.recovered", "功能一", "累计回收", "元", "卖出回收现金", "全回测期",
               "sum(sell_amount)", "stats/backtest", 0, None, "{value:.2f}"),
    NumberSpec("f1.bt.mv", "功能一", "期末市值", "元", "剩余份额×期末点位", "期末",
               "shares*last_price", "stats/backtest", 0, None, "{value:.2f}"),
    NumberSpec("f1.bt.pnl", "功能一", "累计盈亏", "元", "已实现+未实现", "全回测期",
               "recovered+mv-invested", "stats/backtest", None, None, "{value:.2f}"),
    # ---- 功能二
    NumberSpec("f2.current.pct", "功能二", "当前估值分位", "%", "扩张窗口分位", "最新交易日",
               "valuation_percentile_inc", "fundamental cache", 0, 100, "{value:.2f}%"),
    NumberSpec("f2.current.value", "功能二", "当前估值", "倍", "时点值", "最新交易日",
               "pe/pb/ps", "fundamental cache", None, None, "{value:.2f} 倍"),
    NumberSpec("f2.cond.net_ev_mean", "功能二", "净期望均值", "%", "扣费后期望", "持有 N 季",
               "p_w*W_mean+p_l*L_mean+p_z*0-cost ≡ mean(all returns)-cost", "screen/criteria", None, None, "{value:+.2f}%"),
    NumberSpec("f2.cond.net_ev_median", "功能二", "净期望中位", "%", "扣费后中位", "持有 N 季",
               "p_w*W_med+p_l*L_med+p_z*0-cost", "screen/criteria", None, None, "{value:+.2f}%"),
    NumberSpec("f2.cond.win", "功能二", "胜率", "%", "样本比例", "持有 N 季",
               "wins/n", "screen/criteria", 0, 100, "{value:.1f}%"),
    NumberSpec("f2.cond.plr_mean", "功能二", "盈亏比（均值）", "倍", "平均盈利/|平均亏损|", "持有 N 季",
               "mean(win)/|mean(loss)|", "screen/criteria", 0, None, "{value:.2f}"),
    NumberSpec("f2.cond.plr_median", "功能二", "盈亏比（中位）", "倍", "盈利中位/|亏损中位|", "持有 N 季",
               "median(win)/|median(loss)|", "screen/criteria", 0, None, "{value:.2f}"),
    NumberSpec("f2.etf.size", "功能二", "基金净资产规模（估算）", "亿元",
               "最新正式披露总份额×最新官方单位净值（估算；份额日期与净值日期分别标注）", "最新正式份额日/最新官方净值日",
               "shares*nav/1e8", "沪深交易所日度总份额、官方单位净值", 0, None, "{value:.2f} 亿"),
    # ---- 功能三
    NumberSpec("f3.zone.share", "功能三", "五分区占比", "%", "全市场等权指数占比", "当日",
               "count(zone)/count(all)", "distribution", 0, 100, "{value:.2f}%"),
    NumberSpec("f3.denom", "功能三", "计入指数数", "只", "当日有效分母", "当日",
               "count(valid)", "distribution", 0, None, "{value:d} 只"),
)

BY_KEY = {s.key: s for s in SPECS}


def validate(key: str, value: float | int | None) -> None:
    """范围校验；None 允许（表示未取到，报告必须显示为有解释的缺省）。"""
    spec = BY_KEY.get(key)
    if spec is None:
        raise KeyError(f"未登记的数字字段：{key}")
    if value is None:
        return
    if spec.lo is not None and value < spec.lo:
        raise ValueError(f"{key}={value} 低于下限 {spec.lo}{spec.unit}")
    if spec.hi is not None and value > spec.hi:
        raise ValueError(f"{key}={value} 高于上限 {spec.hi}{spec.unit}")


def format_number(key: str, value: float | int | None) -> str:
    """唯一格式化入口：单位、符号、小数位由注册表决定。"""
    spec = BY_KEY.get(key)
    if spec is None:
        raise KeyError(f"未登记的数字字段：{key}")
    if value is None:
        return "—"
    validate(key, value)
    return spec.display.format(value=value)
