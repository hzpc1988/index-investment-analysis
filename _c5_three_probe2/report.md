# 功能二：筛选指数基金ETF

**四条同时满足才入选；没有 ETF 一律否决；取不到数据记未判定，不算否决。**

- 本次 3 只：判定 3（入选 0 / 否决 3）、未判定 0、规模未核实 0。
- 参数：{"low_zone": 0.2, "zone_gate_low": 0.2, "zone_gate_high": 0.8, "max_quarters": 8, "current_window": 0.02, "etf_size_min_yi": 2.0, "etf_exchanges": ["sh", "sz"], "min_low_metrics": 2, "trade_cost": 0.001, "require_c5_fin_growth": true, "rule_version": "183"}

## 入选清单

（本次无入选）

## 否决清单

| 指数 | 代码 | 原因 | 说明 |
|---|---|---|---|
| 中国互联网30 | 930604 | c5_financial_decline | 条件5：PE/归母净利润TTM：-12.81%；PB/归母净资产：+1.03%；PS/营业总收入TTM：+2.77% |
| 全球中国互联网 | 930796 | c5_financial_decline | 条件5：PE/归母净利润TTM：-9.32%；PB/归母净资产：+3.07%；PS/营业总收入TTM：+3.45% |
| 中国互联网50 | H30533 | c5_financial_decline | 条件5：PE/归母净利润TTM：-10.33%；PB/归母净资产：+3.14%；PS/营业总收入TTM：+4.54% |

## 未判定清单

（无）

## 规模未核实清单

（无）
