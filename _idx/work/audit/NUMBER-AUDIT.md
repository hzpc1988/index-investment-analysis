# 三功能数字独立审计

生成时间：2026-10-31 00:19:39

| 功能 | 检查项 | 结果 | 证据 |
|---|---|---|---|
| 功能一 | 报告目录存在 | FAIL | _cs_final_v146 |
| 功能二 | 数字血缘 manifest 存在 | PASS | number_manifest.json |
| 功能二 | 计数自洽 | PASS | counts.total=557 rows=557 |
| 功能二 | selected 行数 | PASS | counts=15 csv=15 |
| 功能二 | rejected 行数 | PASS | counts=542 csv=542 |
| 功能二 | unjudged 行数 | PASS | counts=0 csv=0 |
| 功能二 | 入选行分位/ETF规模范围 | FAIL | ?；?:当前PE分位/估值；?:当前PB分位/估值 |
| 功能二 | ETF规模日期列已删除 | PASS | selected.csv 列名 |
| 功能二 | 条件明细含净期望 | FAIL | 条件3列 |
| 功能二 | 条件3/4季度算术 | PASS | 检查 630 个季度；全部通过 |
| 功能三 | 报告目录存在 | FAIL | _distribution_v137 |
| 功能三 | 全历史计数 manifest 存在 | FAIL | history_manifest.json |
| 功能一 | 显示数字 manifest 存在 | FAIL | display_manifest.json |
| 功能二 | 显示数字 manifest 可读 | PASS | 1573 个数字 |
| 功能二 | 显示数字无歧义 | PASS | ambiguous=0 |
| 功能二 | 显示数字非空 | PASS | count=1573 |
| 功能二 | 逐单元格清单非空 | PASS | cell_count=1829 |
| 功能二 | 出生证数量=显示数字 | PASS | certs=1573 numbers=1573 |
| 功能三 | 显示数字 manifest 存在 | FAIL | display_manifest.json |
| 功能三 | 目标日期存在 | FAIL | CSV 为空 |

通过 12 / 20；失败 8。
