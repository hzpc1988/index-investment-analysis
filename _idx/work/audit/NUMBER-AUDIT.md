# 三功能数字独立审计

生成时间：2026-10-28 17:46:24

| 功能 | 检查项 | 结果 | 证据 |
|---|---|---|---|
| 功能一 | 报告文件存在 | PASS | C:\Users\投资部\Documents\deepseek-harness\default-workspace\_cs_final_v148 |
| 功能一 | 回测明细 CSV 存在 | PASS | 3 份 |
| 功能一 | PB 逐行勾稽 | PASS | 全部行通过 |
| 功能一 | PB 累计买入=Σ买入 | PASS | 3399309.20 vs 3399309.19 |
| 功能一 | PB 累计回收=Σ卖出 | PASS | 1236573.41 vs 1236573.41 |
| 功能一 | PB XIRR 可复算 | PASS | +10.85% |
| 功能一 | PB 同起始买入持有可复算 | PASS | +29.67% |
| 功能一 | PB 未平仓有实际天数 | PASS | 未平仓行在逐轮明细中 |
| 功能一 | 5.1 表头无“浮动盈亏”歧义 | PASS | 表头与口径说明已改为累计盈亏 |
| 功能一 | PE 逐行勾稽 | PASS | 全部行通过 |
| 功能一 | PE 累计买入=Σ买入 | PASS | 2304645.05 vs 2304645.21 |
| 功能一 | PE 累计回收=Σ卖出 | PASS | 288944.25 vs 288944.25 |
| 功能一 | PE XIRR 可复算 | PASS | -7.57% |
| 功能一 | PE 同起始买入持有可复算 | PASS | +25.61% |
| 功能一 | PE 未平仓有实际天数 | PASS | 未平仓行在逐轮明细中 |
| 功能一 | 5.1 表头无“浮动盈亏”歧义 | PASS | 表头与口径说明已改为累计盈亏 |
| 功能一 | PS 逐行勾稽 | PASS | 全部行通过 |
| 功能一 | PS 累计买入=Σ买入 | PASS | 4623860.65 vs 4623860.64 |
| 功能一 | PS 累计回收=Σ卖出 | PASS | 1780279.11 vs 1780279.08 |
| 功能一 | PS XIRR 可复算 | PASS | +14.43% |
| 功能一 | PS 同起始买入持有可复算 | PASS | +12.09% |
| 功能一 | PS 未平仓有实际天数 | PASS | 未平仓行在逐轮明细中 |
| 功能一 | 5.1 表头无“浮动盈亏”歧义 | PASS | 表头与口径说明已改为累计盈亏 |
| 功能一 | 数字血缘 manifest 存在 | PASS | number_manifest.json |
| 功能一 | 5.1 标出同起始基准 | PASS | 买入持有同起始累计/年化 |
| 功能一 | 5.1 标出峰值净投入 | PASS | 区分本金与毛流水 |
| 功能一 | 5.1 不再直接裁决跑赢/跑输 | PASS | XIRR vs BH 口径说明 |
| 功能二 | 数字血缘 manifest 存在 | PASS | number_manifest.json |
| 功能二 | 计数自洽 | PASS | counts.total=557 rows=557 |
| 功能二 | selected 行数 | PASS | counts=34 csv=34 |
| 功能二 | rejected 行数 | PASS | counts=523 csv=523 |
| 功能二 | unjudged 行数 | PASS | counts=0 csv=0 |
| 功能二 | 入选行分位/ETF规模范围 | PASS | 全部通过 |
| 功能二 | ETF规模日期列已删除 | PASS | selected.csv 列名 |
| 功能二 | 条件明细含净期望 | PASS | 条件3列 |
| 功能二 | 条件3/4季度算术 | PASS | 检查 566 个季度；全部通过 |
| 跨功能 | 930721 当前 PE/PB/PS 一致 | PASS | 功能一 manifest=功能二 results.json |
| 功能三 | 数字血缘 manifest 存在 | PASS | number_manifest.json |
| 功能三 | PE 五区合计=100% | PASS | 全部通过 |
| 功能三 | PE 日期单调 | PASS | 1992-05-19→2026-10-27 |
| 功能三 | PE 最新日 | PASS | 2026-10-27 |
| 功能三 | PB 五区合计=100% | PASS | 全部通过 |
| 功能三 | PB 日期单调 | PASS | 1992-07-01→2026-10-27 |
| 功能三 | PB 最新日 | PASS | 2026-10-27 |
| 功能三 | PS 五区合计=100% | PASS | 全部通过 |
| 功能三 | PS 日期单调 | PASS | 1994-08-31→2026-10-27 |
| 功能三 | PS 最新日 | PASS | 2026-10-27 |
| 功能三 | 全历史计数 manifest 存在 | PASS | history_manifest.json |
| 功能三 | 全历史逐日计数复算 | PASS | 检查 24558 行 |
| 功能一 | 显示数字 manifest 可读 | PASS | 5739 个数字 |
| 功能一 | 显示数字无歧义 | PASS | ambiguous=0 |
| 功能一 | 显示数字非空 | PASS | count=5739 |
| 功能一 | 逐单元格清单非空 | PASS | cell_count=5271 |
| 功能一 | 出生证数量=显示数字 | PASS | certs=5739 numbers=5739 |
| 功能二 | 显示数字 manifest 可读 | PASS | 3480 个数字 |
| 功能二 | 显示数字无歧义 | PASS | ambiguous=0 |
| 功能二 | 显示数字非空 | PASS | count=3480 |
| 功能二 | 逐单元格清单非空 | PASS | cell_count=1854 |
| 功能二 | 出生证数量=显示数字 | PASS | certs=3480 numbers=3480 |
| 功能三 | 显示数字 manifest 可读 | PASS | 47 个数字 |
| 功能三 | 显示数字无歧义 | PASS | ambiguous=0 |
| 功能三 | 显示数字非空 | PASS | count=47 |
| 功能三 | 逐单元格清单非空 | PASS | cell_count=47 |
| 功能三 | 出生证数量=显示数字 | PASS | certs=47 numbers=47 |
| 功能三 | PE 最新日逐指数复算 | PASS | manifest 分母 536 / CSV 536；五区 32.09/21.08/29.48/10.07/7.28 vs 32.09/21.08/29.48/10.07/7.28 |
| 功能三 | PB 最新日逐指数复算 | PASS | manifest 分母 520 / CSV 520；五区 39.23/18.08/25.96/8.65/8.08 vs 39.23/18.08/25.96/8.65/8.08 |
| 功能三 | PS 最新日逐指数复算 | PASS | manifest 分母 530 / CSV 530；五区 26.04/16.23/25.28/13.58/18.87 vs 26.04/16.23/25.28/13.58/18.87 |

通过 67 / 67；失败 0。
