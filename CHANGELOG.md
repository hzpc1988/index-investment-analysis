# 变更日志

## v32 · 2026-10-18

报告可用性修正：宽表右侧渐隐 + 表头吸顶（实测 9/18 张表横向溢出，数据没丢但读者看不出没丢）；补回归 36 项、不变量 24 条（E42）

改动文件：
- `VERSION`
- `manifest.json`
- `report.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v31 · 2026-10-18

发布链自检加固：版本锚点未命中改为硬错误并整批回滚；补 1 项回归锁死锚点格式（35 项），不变量 23 条（E41）

改动文件：
- `VERSION`
- `manifest.json`
- `release.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v30 · 2026-10-18

v29/v30 真实数据首跑实测：账本不可算原因码自证、时间分布改按连续段判、归因交叉核对改真实交易、低有效N整行降级、基金字段如实披露数据源缺失，回归34项不变量22条

改动文件：
- `README.md`
- `VERSION`
- `cache/cn/000300/fs.parquet`
- `cache/cn/000300/fundamental.parquet`
- `cache/cn/000300/index.parquet`
- `cache/fs/cn/000300.json`
- `cache/fundamental/cn/000300.json`
- `cache/index/cn/000300.json`
- `config.py`
- `data_source.py`
- `manifest.json`
- `precompute.py`
- `release.py`
- `report.py`
- `run.py`
- `stats/attribution.py`
- `stats/stats_hold.py`
- `stats/test_stats.py`
- `复核证据/verify_ttm_start.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v28 · 2026-10-18

金融工程复核：修盈亏比算法与合成数据爆值，补4处误读风险与3个链路缺陷，回归28

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `report.py`
- `run.py`
- `stats/attribution.py`
- `stats/stats_hold.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v28 · 2026-10-18

金融工程专家独立复核（第 11 位专家）→ 修 2 个算法错误 + 4 处误读风险 + 3 个链路缺陷；回归 28 项（+9）

### 修掉的算法错误（会影响结论，不只是显示）

1. **盈亏比算法错**（`stats/stats_hold.py:summarize`）：原来只给 `mean(盈利)/|mean(亏损)|`（均值比）。
   样本不均衡时系统性偏差——实测 3 胜 1 负：均值比 0.200 vs 总和比 0.600，**差 3 倍**。
   「胜率 × 盈亏比 > 1 才正期望」这条判断只有**总和口径** Σ盈利/|Σ亏损| 才自洽，
   用均值比会得出「胜率 75% 却巨额负期望」的矛盾结论。现两个口径并列输出，`plr_sum` 进报告主表。

2. **合成数据生成器在数学上会爆**（`run.py:synthetic_daily`）：
   PE 用 `exp(0.02*(16/pe − 1))` 做回复，PE 低位时该项 = +0.045/日（约年化 +1600%），
   把 PE 推到 **353.7**（真实沪深300 峰值约 50），点位 20 年涨 **33.8 倍**（真实约 4.6 倍）。
   于是出现「均值 +307% / 中位 −46%」的格子——数字没错，是数据不像市场。
   现改为对数域 OU + 硬边界（越界直接 AssertionError，不静默夹紧）。

### 修掉的链路缺陷

3. **合成数据忽略 `code` 参数**：沪深300/恒生/标普500 跑出**完全相同**的数据
   （报告 130210/130216/130208 字节，末值 cp 精确相等）。看着像「三个市场都跑通了」，
   实际港股/美股特有分支（无 `r_cp`、fs 类型不同）一个都没走到。
   现 seed 掺入 `sha256(code)`（不用内置 `hash()`——受 PYTHONHASHSEED 影响，
   实测两次运行 1188.26 vs 1456.94，不可复现），且港美股 `r_cp` 如实置 None。

4. **CSV 附件互相覆盖**：固定名 `汇总.csv`，同目录跑第二个指数就把第一个覆盖掉，
   且是静默覆盖。现改为 `{code}_汇总.csv`。

5. **CSV 列名畸形**：从 HTML 表头剥标签生成列名，剥出 `盈亏比(总和(期望用))` 这种名字，
   且与末尾手写列重复。现统一取 `IND_HEADERS` 的纯文本键。

### 修掉的误读风险（数字没错，但读者会读错）

6. **收益率会被读成年化**：加「所有收益率都是该持有期累计，不是年化」横幅。
   2 季 +35% 年化约 +16.5%/年，按年化读会把涨幅放大 4 倍。
7. **均值被极端样本俘获**：并列输出 `ret_trimmed`（截尾均值，去上下各 2.5%）与
   `ret_geometric`（几何均值），并提示「看典型体验请看中位数」。
8. **残差列 60 行全是 0.0000%**：删除该列，改为表下一句「全部 N 格残差上界 X.XXe-XX」。
   既无信息量，又与「残差是数学闭合」那条说明自相矛盾。
9. **降级标一刀切**：`n_eff<30` 在 180 格里全部触发，1 季（≈19）与 12 季（≈2）打同一个标。
   保持 `MIN_INDEPENDENT_N=30` 不动（方案的数），另加 `<10`/`10~29` 两档**披露分层**。
10. **CI 空 ≠ 区间窄**：空区间标注「(块不足，不可估)」，不再与降级共用一个 ⚠️。

### 待甲方裁定（只登记，未改方案）

`论证过程记录.md` 新增 §六，登记 R1（除数项命名把分红也算进去了）、
R3（有效 N 分档是否入方案）、R4（Newey-West 滞后阶按频率还是按持有期）。
**R2 是金融工程专家提出「方案符号写反」，经三条独立路径复核后判定：方案正确、专家算错**
（−58.04% 是 Δln 口径，折百分数约 −44.12%）。

### 回归

19 → **28** 项，新增 9 项锁死上述每条：`test_plr_sum_is_total_ratio`、
`test_plr_sum_matches_expectation_sign`、`test_robust_return_measures`、
`test_synthetic_data_in_realistic_range`、`test_synthetic_differs_by_code_and_is_reproducible`、
`test_simple_return_never_below_minus_one`、`test_holding_steps_uses_trading_days`、
`test_residual_self_check_cannot_be_faked_as_pass`、`test_zero_return_disclosed`。

## v27 · 2026-10-18

P0–P6 全线施工：§五 六层架构 13 模块全部落地（契约层防未来函数/数据层令牌桶分片降级/预计算层断点续传/统计层五分位模块/报告层8段/编排层），合成数据端到端出报告 180 格，回归 19 项，自检加架构完整性

改动文件：
- `README.md`
- `SKILL.md`
- `VERSION`
- `analyze.py`
- `config.py`
- `manifest.json`
- `precompute.py`
- `preflight.py`
- `release.py`
- `report.py`
- `run.py`
- `selfcheck.py`
- `stats/attribution.py`
- `stats/calendar.py`
- `stats/correlation.py`
- `stats/fundamentals.py`
- `stats/stats_hold.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v26 · 2026-10-18

P1 数据基础三层落地（config/contracts/data_source）+ engine→stats 目录对齐方案§五 + 统计层修 3 个真 bug + 回归 19 项

改动文件：
- `README.md`
- `VERSION`
- `analyze.py`
- `config.py`
- `contracts.py`
- `data_source.py`
- `gsync.py`
- `manifest.json`
- `selfcheck.py`
- `stats/__init__.py`
- `stats/percentile.py`
- `stats/test_stats.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v24 · 2026-10-18

bootstrap 补 git 身份兜底（新沙箱缺 user.name/email 会导致 commit 失败）

改动文件：
- `VERSION`
- `bootstrap.py`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v23 · 2026-10-18

新增 README（对齐参照仓库结构：唯一权威源/目录/三道拦截/能力边界/口径纪律）

改动文件：
- `README.md`
- `VERSION`
- `manifest.json`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v22 · 2026-10-18

网盘发布 v21 完成（远端 size 逐字节核对）+ 票据上传助手

改动文件：
- `VERSION`
- `manifest.json`
- `复核证据/put_pending.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v21 · 2026-10-18

修正 CHANGELOG 中文路径转义、方案 §0.1 真源表述、precommit 误读残留提交信息

改动文件：
- `CHANGELOG.md`
- `VERSION`
- `manifest.json`
- `precommit_check.py`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v20 · 2026-10-18

修正 CHANGELOG 中文路径转义与方案 §0.1 版本真源表述

改动文件：
- `VERSION`
- `manifest.json`
- `release.py`
- `架构论证方案.html`
- `架构论证方案.md`
- `论证过程记录.html`
- `论证过程记录.md`

## v19 · 2026-10-18

新增 VERSION 真源 / release 唯一入口 / githooks 强制拦截 / bootstrap 零凭证 / preflight 六项自检 / analyze 占位

改动文件：
- `"\346\236\266\346\236\204\350\256\272\350\257\201\346\226\271\346\241\210.html"`
- `"\346\236\266\346\236\204\350\256\272\350\257\201\346\226\271\346\241\210.md"`
- `"\350\256\272\350\257\201\350\277\207\347\250\213\350\256\260\345\275\225.html"`
- `"\350\256\272\350\257\201\350\277\207\347\250\213\350\256\260\345\275\225.md"`
- `.gitignore`
- `VERSION`
- `analyze.py`
- `bootstrap.py`
- `githooks/pre-commit`
- `githooks/pre-push`
- `install_hooks.py`
- `manifest.json`
- `precommit_check.py`
- `preflight.py`
- `release.py`
- `selfcheck.py`

