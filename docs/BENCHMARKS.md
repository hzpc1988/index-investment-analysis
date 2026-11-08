# 全量基准（当前）

> 目的：给功能一、功能二一个**可复跑、可核对**的当前基准，避免使用过期数字。
> 历史版本不再保留重复的旧基准文件；历史变化见 `CHANGELOG.md`。

## 功能一：全指数估值分布

当前输出目录示例：`_distribution_manifest/`

| 指标 | 最新日期 | 计入指数（分母） | CSV 行数 |
|---|---:|---:|---:|
| PE | 2026-10-27 | 536 | 8391 |
| PB | 2026-10-27 | 520 | 8360 |
| PS | 2026-10-27 | 530 | 7807 |

最新五区占比见 `distribution_*.csv` 最后一行；逐指数血缘见
`number_manifest.json`，显示数字清单见 `display_manifest.json`。

## 功能二：筛选指数基金ETF

当前输出目录示例：`_screen_v226/`

| 项目 | 当前值 |
|---|---:|
| 扫描指数 | 557 |
| 入选 | 17 |
| 否决 | 540 |
| 未判定 | 0 |
| 规模未核实 | 0 |
| ETF 规模口径 | 最新交易日总市值（份额 × 收盘价） |
| 数据日期 | 2026-10-30 |

计数以 `results.json` 的 `counts` 为准；`selected.csv` / `rejected.csv` /
`unjudged.csv` 行数必须与其一致（由 `number_audit.py` 自动核对）。

## 复跑与审计

```bash
python screen.py --workers 4
python distribution.py
python number_audit.py --f1 <估值分布目录> --f2 <选指目录> --f3 <指数分析目录>
```

不写无法复现的“秒数”；耗时以实际运行的 stdout 为准。

> 数据范围：全市场当前指数池 + 每只指数全部可用历史 + 同一数据截止日；审计必须固定同一快照。
