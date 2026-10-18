# 变更日志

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

