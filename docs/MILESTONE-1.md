# 里程碑 1 交付说明

## 目标

1. 事实层收口到核心指标；
2. 每个显示数字有出生证；
3. 10 条性质测试；
4. 快照 MVP。

## 1. 事实层

新增 `facts.py`：核心指标只定义一次。

覆盖：

- 最新 PE/PB/PS 与分位；
- 五分区 `zone_of / zone_index / zone_counts / zone_shares`；
- 持有期 `hold_stats`（胜率、均值/中位收益、均值/中位盈亏比）；
- 净期望 `net_ev`；
- XIRR、同起始买入持有 `buy_hold`。

`distribution.py` 的五区落区已改为调用 `facts.zone_index`，不再在分布模块里重写边界。

## 2. 出生证

新增 `birth_certificate.py`：

- 输入：`display_manifest.json`（每个数字 token 的表/行/列/单位/上下文）；
- 输出：`birth_certificates.json`；
- 每张证记录：
  - 值、单位、行标签、列头；
  - 功能、版本；
  - 可匹配的 `facts.py` 公式；
  - 来源 `display_manifest` / `number_manifest` 的 sha256；
- 匹配不到事实层公式时明确写 `context-only`，不冒充“已证明公式”。

三功能报告写盘时会自动生成；当前三份报告的出生证已生成。

## 3. 十条性质测试

`stats/test_properties.py`：

1. 五分区边界；
2. 分区计数与门控；
3. 五区占比合计为 1；
4. 输入顺序不改变分区计数；
5. 持有期均值/中位/盈亏比；
6. 净期望公式；
7. XIRR 回代 NPV≈0；
8. XIRR 同号现金流无解；
9. 买入持有；
10. 出生证列头到事实层的映射。

已纳入 `ci_check.py` 平台回归。

## 4. 快照 MVP

新增 `snapshot.py`：

```bash
python snapshot.py create --out _snapshots/v158
python snapshot.py verify --dir _snapshots/v158
```

MVP 记录：

- 代码/文档/配置/缓存文件的逐文件 sha256 与大小；
- VERSION、环境；
- 不复制 742MB 缓存（后续 `--copy-cache` 再加）。

验证会报告：缺失、变化、新增文件。

## 当前结果

- 独立审计：**67 项，0 失败**；
- 报告出生证：三功能均有；
- 性质测试：10 条通过；
- 快照：可创建/可验证；
- 版本：v158（本文件发布时）。

## 仍未完成（里程碑 2/3）

- 事实层覆盖全部报告页，而不只是核心指标；
- 出生证对每个派生值给出可机器验证的公式证明；
- 故障注入与符号证明；
- 快照复制缓存/离线还原；
- 全量历史逐指数明细。
