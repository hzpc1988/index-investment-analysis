# 功能二：筛选指数基金ETF

**四条同时满足才入选；没有 ETF 一律否决；取不到数据记未判定，不算否决。**

- 本次 1 只：判定 1（入选 0 / 否决 1）、未判定 0、规模未核实 0。
- 参数：{"low_zone": 0.2, "zone_gate_low": 0.2, "zone_gate_high": 0.8, "max_quarters": 8, "current_window": 0.02, "etf_size_min_yi": 2.0, "etf_exchanges": ["sh", "sz"], "min_low_metrics": 2, "trade_cost": 0.001, "require_c5_fin_growth": true, "rule_version": "181"}

## 入选清单

（本次无入选）

## 否决清单

| 指数 | 代码 | 原因 | 说明 |
|---|---|---|---|
| CS计算机 | 930651 | c5_financial_decline | 条件5：PE/归母净利润TTM：+20.09%；PB/归母净资产：+2.27%；PS/营业总收入TTM：-1.62% |

## 未判定清单

（无）

## 规模未核实清单

（无）
