# 里程碑 2、3 交付说明

## 里程碑 2：故障注入 + 公式证明

### 故障注入

`fault_injection.py` 不修改真实报告：复制到临时目录，注入已知错误，再调用
`number_audit` 的审计函数，验证审计能否抓住。

当前结果：**9/9 被抓住**。

覆盖：

- 功能三历史分母 +1；
- 功能三五区占比 +1pp；
- 功能一净投入 +1 元；
- 功能一现金流 +100 元；
- 功能二入选计数 +1；
- 功能二 ETF 规模=0；
- 功能二条件 EV +0.001；
- display manifest 人为标 ambiguous=1；
- 出生证数量 −1。

报告：[FAULT-INJECTION.md](../../_idx/work/audit/FAULT-INJECTION.md)（工作区路径）。

### 公式证明

`formal_proofs.py`：不依赖 SymPy/Z3，做两类严格检查：

1. **有限域穷举**：分区边界 0.00–100.00 万分位全部枚举；
2. **Fraction 有理数恒等式**：五区占比、净期望、盈亏比、买入持有；
3. **数值证明**：XIRR 代回 NPV≈0。

当前结果：**6/6 通过**。

报告：[FORMAL-PROOFS.md](../../_idx/work/audit/FORMAL-PROOFS.md)。

### 快照升级

`snapshot.py` 现在支持：

```bash
python snapshot.py create --out _snapshots/v159
python snapshot.py create --out _snapshots/v159 --copy-payload
python snapshot.py verify --dir _snapshots/v159
python snapshot.py restore --dir _snapshots/v159 --yes
```

- 默认只记录哈希；
- `--copy-payload` 复制文件，可离线 restore；
- restore 前先 verify，不会恢复半个包。

## 里程碑 3：全表 manifest + 夜间审计

### 全表 manifest

- `display_manifest.json` 现在含 `numbers`（每个数字 token）和 `cells`（每个表格单元格，含文本单元格）；
- `birth_certificates.json` 为每个数字给出单位/上下文/事实公式/来源 manifest sha；
- 功能三 `history_manifest.json` 保存全历史逐日五区计数；
- 三功能都有 `number_manifest.json`。

### 夜间审计

`nightly_audit.py` 一次跑：

1. `number_audit`（67 项）；
2. `fault_injection`；
3. `formal_proofs`；
4. `snapshot verify`；
5. `selfcheck`。

CI 每次提交跑快速测试；夜间/发版用本脚本。

```bash
python nightly_audit.py \
  --f1 <功能一目录> --f2 <功能二目录> --f3 <功能三目录> \
  --snapshot _snapshots/v159
```

## 结果

- 独立审计：**67 项，0 失败**；
- 故障注入：**9/9 抓住**；
- 公式证明：**6/6 通过**；
- 快照：create/verify/payload/restore 可用；
- 显示数字：每个 token + 每个单元格有 manifest；
- 历史计数：功能三逐日五区已落盘。

## 仍需说明

- 事实层目前覆盖核心指标，未覆盖全部派生展示公式；
- 功能三历史明细是**每日五区计数**，还没有 557×8391 的逐指数历史明细表；
- 快照默认不复制 742MB 缓存，只有 `--copy-payload` 才复制；
- 故障注入覆盖 9 类已知错误，不等于覆盖所有错误。
