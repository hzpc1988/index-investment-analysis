# 功能二 N=1..8 季 核查审计报告

- 日期：2026-10-30
- 版本：v181
- 范围：功能二「筛选指数基金ETF」条件（3）/（4）的持有期
- 变更：`N=1..12 季` → `N=1..8 季`

## 一、变更结论

功能二条件（3）和（4）的持有期已统一改为 **N=1..8 季**。

- 功能一（单指数分析）仍为 **1~12 季**，未改动。
- 条件（1）（2）未改动。
- 条件（3）窗口口径保持 `w=2.5` 个百分点、上界卡 20%、单边截断标注。
- 条件（4）成本口径保持不变。

## 二、代码核查

| 文件 | 检查项 | 结果 |
|---|---|---|
| `screen.py` | `PARAMS["max_quarters"]` | **8** |
| `screen.py` | 条件3/4 调用 `max_quarters` | 使用 `PARAMS["max_quarters"]` |
| `stats/criteria.py` | `MAX_QUARTERS` | **8** |
| `stats/criteria.py` | 季度统计、相邻正对 | 1..8 内判定 |
| `stats/criteria.py` | 失败原因文案 | `N=1..8` |
| `stats/criteria.py` | 条件3/4 函数文档 | `1~8 季度` |

## 三、文字核查

| 位置 | 结果 |
|---|---|
| 架构方案 §1.3 条件（3） | `N=1..8 季` |
| 架构方案 §1.3 条件（4） | `N=1..8 季` |
| 架构方案 §4.4 条件3 | `N=1..8 季` |
| 架构方案 §4.5 条件4 | `N=1..8 季` |
| 架构方案 §4.7 参数 | `max_quarters=8` |
| `docs/BENCHMARKS.md` | 已更新为本次全量结果 |

## 四、静态残留扫描

功能二范围内：

```text
N=1..12         0 处
max_quarters=12 0 处
MAX_QUARTERS=12 0 处
1~12 季度       0 处
```

### 保留 1~12 的位置（非功能二）

以下是功能一或共享底层默认值，功能二显式传入 8，**不能改**：

- `report.py`：功能一持有期展示
- `run.py`：功能一参数
- `stats/attribution.py`：功能一归因
- `stats/stats_hold.py`：共享默认值，功能二调用时传 8
- `stats/tradingcal.py`：共享默认值，功能二调用时传 8
- `架构论证方案.md` §1.1/§3.3 等功能一说明

## 五、自动测试

| 检查 | 结果 |
|---|---|
| `stats/test_platform.py` | 通过 |
| `stats/test_number_contract.py` | 通过 |
| `ci_check.py --quick` | 通过 |

## 六、全量运行核查

运行命令：

```bash
python screen.py --screen-only --workers 8 --out _screen_n8_v181
```

参数：

```json
{
  "max_quarters": 8,
  "current_window": 0.02,
  "low_zone": 0.2,
  "min_low_metrics": 2,
  "trade_cost": 0.001,
  "rule_version": "181"
}
```

结果：

| 项目 | 数值 |
|---|---:|
| 扫描指数 | 557 |
| 判定 | 557 |
| 未判定 | 0 |
| 入选 | **34** |
| 否决 | **523** |
| 规模未核实 | 0 |
| 用时 | 272 秒 |

输出目录：

```text
_screen_n8_v181/
├── report.html
├── report.md
├── selected.csv
├── rejected.csv
├── unjudged.csv
├── size_unknown.csv
└── results.json
```

## 七、审计结论

**PASS**

功能二条件（3）/（4）已全部由 `N=1..12` 调整为 `N=1..8`；代码、文档、参数、测试、全量运行结果一致；功能一 1~12 季保持不变。
