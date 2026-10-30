# 功能二全面审计报告

- 日期：2026-10-31
- 版本：v189
- 范围：功能二「筛选指数基金ETF」条件（1）~（5）、代码、公式、数字输出、通用性、报告展示

## 一、审计结论

**PASS（带口径说明）**

- 文字与代码一致：条件1~5均已在 `架构论证方案.md` 与 `screen.py` 落地。
- 功能二全量：557 只全部判定，15 入选，542 否决，0 未判定。
- 数字输出：results.json / selected.csv / rejected.csv / unjudged.csv / report.html / report.md 同源。
- 功能一、功能三未改。
- 已记录通用性边界：条件5财务字段来源与跨市场兜底、财报披露时点。

## 二、代码与公式逐项对照

| 条件 | 文字 | 代码 | 审计结果 |
|---|---|---|---|
| 条件1 | 满100交易日，曾≤20%且曾>80% | `_gate_info` + `zone_gate_status` | 一致 |
| 条件2 | 有 ETF，最大规模 >2亿 | `_etf_judge` / `_decide_etf` | 一致 |
| 条件3 | 当前至少2个分位≤20%；w=2pp；上界20%；N=1..8；所有当前低区指标各有相邻N/N+1；均值+中位净EV>0；扣实际费率+0.1% | `PARAMS.current_window=0.02`、`min_low_metrics=2`、`window` 过滤、`stats.criteria.test_low_zone`、`c4_all_ok` | 一致 |
| 条件4 | 三个指标历史全低区；各存在相邻N/N+1；双口径净EV>0；N=1..8 | `test_low_zone(window=None)` + `c5_all_ok` | 一致 |
| 条件5 | 每个当前≤20%指标对应财务最新报告期严格上升；PE→归母净利润TTM；PB→归母净资产；PS→营业总收入TTM | `c5_financial_growth()`；`q.ps.npatshaoehopc.ttm`、`q.bs.tetshaoehopc.t`、`q.ps.toi.ttm` | 一致 |
| 成本 | 实际管理费/托管费/销售服务费/其他/税费 + 0.1% | `annual_fee` 来自 ETF 页面；`trade_cost=0.001`；`C_N=fee*N/4+0.001` | 一致 |
| T+1 | 信号日下一交易日收盘 | `stats_hold.collect_trades` | 一致 |
| N范围 | N=1..8 | `screen.PARAMS.max_quarters=8`；`criteria.MAX_QUARTERS=8` | 一致 |

## 三、条件5字段与通用性

字段：

```text
PE → q.ps.npatshaoehopc.ttm
PB → q.bs.tetshaoehopc.t（缺失时 q.bs.toe.t 总权益；再缺时 mc/pb）
PS → q.ps.toi.ttm
```

- 财务口径：指数口径，最新已披露两期报告。
- 严格大于；任一当前低分位指标未上升 → 条件5不通过。
- 缺数据/不足两期 → 未判定。
- 跨市场兜底仅功能二开启；`contracts.normalize_fin` 默认关闭，功能一/三不受影响。

### 通用性边界

1. 不同指数最新财报期可能不同（2025-12-31 / 2026-06-30 / 2026-09-30），条件5按各自“最新两期”比较，不强行对齐同一自然季度。
2. PB 在缺归母净资产时使用总权益 `toe.t`；报告标签仍按“归母净资产”展示，需知悉这是**字段兜底**，不是严格归母口径。
3. 条件5只对已通过条件1~4的候选取财报，避免全量白取。
4. ETF 跟踪误差未作为硬门槛，只在结果中展示；条件3/4的净EV已扣费率与交易成本，但未扣跟踪误差。

## 四、数字输出完整性

全量结果：

```text
total=557
selected=15
rejected=542
unjudged=0
size_unknown=0
judged=557
```

文件一致性：

- `results.json` rows=557，counts.total=557
- `selected.csv`=15 行
- `rejected.csv`=542 行
- `unjudged.csv`=0 行
- 报告 HTML / Markdown / CSV 均由同一 `rows` 生成

功能二审计工具 `number_audit.py --f2 _screen_v189_layout`：

- 功能二入选行分位/ETF规模检查：通过
- 条件明细含净期望：通过
- 条件3/4 quarters 独立重算：通过
- 功能一/三检查失败仅因本次审计目录没有旧功能一/三输出，与功能二无关

## 五、展示审计（v189）

5 列：

```text
指数/ETF/规模 | 当下估值/分位 | 历史当下估值买入统计 | 历史低估区买入统计 | 业绩增长
```

- 首列 150px：指数名+代码、ETF代码+简称、规模各一行。
- 估值列 72px：PE/PB/PS 各三行；≤20% 分位标绿。
- 第 2~5 列统一左对齐。
- 业绩增长列 132px：指标名一行、数值一行；正绿负红。
- 条件列各 328px，三行 PE/PB/PS 与估值行、业绩增长行同排对齐。

## 六、结论

功能二条件、代码、公式、输出和展示已对齐。

唯一需要在业务上明确的是：PB 的归母净资产缺失时，功能二用总权益 toe.t 兜底，报告标签仍写“归母净资产”。
