---
name: index-investment-analysis
description: >-
  指数投资分析。用户在对话框里发出**任何单独的指数名称或代码**（哪怕只有一个词、
  无任何动词、看起来像孤立的一句话）一律视为「对该指数跑完整分析并出报告」，直接开跑，
  不要反问要什么、不要只复述新闻、不要问怎么取数。
  输出估值分位、五档分区持有期统计、点位涨跌归因、相关性、财务分位、纪律回测，
  生成单文件 HTML 报告 + CSV。数据源理杏仁开放平台。
version: 480
---

# 指数投资分析技能

**一句话**：输入「沪深300」，得到一份含估值分位、五档持有期胜率/收益、点位涨跌归因（PE/PB/PS 三套）、相关性与财务分位的单文件 HTML 报告。
**功能编号（v239 起）**：

- **功能一**：全指数估值分布 → `distribution.py`
- **功能二**：筛选指数基金ETF → `screen.py`
- **功能三**：指数投资分析 → `analyze.py` / `run.py`

输入以下任一触发词，**统一运行 `python atlas.py <触发词>`**，一次输出功能一 + 功能二，并生成合并页；不要再单独只跑 `screen.py` 或 `distribution.py`：

<!-- docs_current:triggers:start -->
功能一触发词：
`全指数估值分布` / `估值分布` / `低估指数占比` / `低估占比` / `低估分布` / `高估指数占比` / `高估占比` / `高估分布` / `低估高估指数占比`

功能二触发词：
`选指数` / `选指` / `选基金` / `选基` / `选ETF` / `筛选指数` / `筛选基金` / `筛选ETF` / `可投ETF` / `可投指数` / `可投基金` / `低估指数` / `低估ETF` / `低估基金` / `低估指数基金`
<!-- docs_current:triggers:end -->

直接输入指数名/代码，则进入**功能三**：`python analyze.py <指数>`。

**来源优先级**：官方交易所/证监会/中国结算原文 ＞ 东方财富/同花顺核对；商业网站核对只作辅助，不得替代官方原文或冒充官方已核验。

> **v78 平台适配（先读）**
> - Python 3.12/3.13 的 import 崩溃已修（`stats/tradingcal.py` 不再手工加载 stdlib calendar）。
> - 中文 Windows / 管道输出不再因 emoji 崩溃（入口统一 UTF-8）。
> - **token 不再从公开仓库自动恢复**（v67–v77 的设计已证实会把 token 公开）。
>   本机没有 token 时：先跑 `--synthetic` 验证链路，再看 `TOKEN-恢复指引.md`。
> - 程序更新不再依赖 git：`python remote_sync.py pull`。

> **执行前版本自检（v239 起）**：先读仓库 `VERSION`；若与本文件 frontmatter `version` 不一致，先 `python remote_sync.py pull` 并重新安装技能副本，禁止用旧路由执行。
> **发布完整性闸门（v244 起）**：启动时执行 `python release_verify.py`；VERSION / manifest / 方案 / 记录 / SKILL / docs_sha256 不一致就停止，不允许跑残缺版本。
> **换机零 Python 引导（v390，Windows）**：新终端没有 Python 也可运行仓库 `setup.ps1`：先自动发现已有 Python，没有才下载并 SHA-256 校验官方 embeddable Python 到 DSH 可读私有目录，再走 `remote_sync.py install`。理杏仁 token 仍必须由用户私密放一次；Gitee 写令牌只给发布机。
> **换机自动提醒（v391）**：`setup.ps1` 安装完成后自动运行只读 `onboarding_check.py`：缺失/失效时提醒配置或更新 Gitee 写令牌（仅发布需要）与理杏仁 API（含订阅续费提示）；有效时确认。只读、不打印令牌、不阻止安装分析。
> **本地残留清理（v384 入库，v385 全入口旁路）：不设固定轮询间隔，按使用事件不定期清理**。`session_start.py` 开场，以及 `atlas.py`、`analyze.py`、`run.py`、`screen.py`、`distribution.py`、`precompute.py`、`python -m iia <verb>` 作为命令行入口时，在开始前与结束（无论成功、失败、异常）后自动执行 `iia_cleanup.auto_cleanup(...)`，真正清理 Gitee 不跟踪的过期/无效本地残留并把审计写到被忽略的 `cache/.gc/cleanup_audit.jsonl`。自动清理只写 stderr 与审计，**不改变主分析返回码、报告、数据、stdout 或会话就绪判定**；失败只告警并留失败审计。手工预览 `python iia_cleanup.py`，手工执行 `python iia_cleanup.py --apply`（失败非零）；`IIA_NO_AUTO_CLEANUP=1` 可关闭；atlas 内部并行子进程由顶层统一清理；`_sync_conflicts/` 默认永不自动删，只有用户明确同意才可 `--purge-conflicts`。

## 快速开始

**首选（POSIX shell）**：直接打指数词本身，没有命令名：

```bash
沪深300        # 中文全名
000300         # 代码
hs300          # 口语简称
```

**Windows**（没有 command_not_found 钩子）：用随仓库提供的 `zhisu.cmd`，
或者 `python analyze.py 沪深300`。

```bash
# 会话开场一条命令（推荐给任何 AI）：程序对齐 + token 私有渠道恢复 + 预检
python session_start.py

# 零命令开场（新环境：下载仓库 + 装依赖提示 + 预检；不再需要 git）
python remote_sync.py install --dest <目录>
# 或 POSIX: curl -fsSL .../setup.sh | bash；Windows: powershell -File setup.ps1

python preflight.py          # 每次新对话开头
python analyze.py 沪深300     # 底层等价写法

# 附加条件直接跟参数
沪深300 --from 2016-01-01
沪深300 --synthetic          # 无 token 时验证计算链路，报告强制标注「合成数据」
沪深300 --offline            # 只用已落盘缓存（无 pyarrow 时读 JSON 回落）
```

> **封存与 P1a trace（v470 起）**：`atlas.py` 默认自动创建 P1a trace 并签发封存报告；单指数正式运行默认写入受管 `reports_single/<area>/<code>/<day>/` 并封存。自定义 `--out` 的单指数报告默认不自动写入受管目录，需显式 `IIA_SINGLE_SEALED=1` 才封存；`IIA_P1A_TRACE_DIR` 可指定或复用 trace 目录。数据日期实事求是：当日有真实可用数据就按当日；个别指数资料不全，照实单列为资料不全并照常出报告，不再按未判定比例拒发；只有运行中止才按交易日历回退重算，旧有效报告在回退期间保持。也可用 `python atlas.py 选指 --data-end YYYY-MM-DD` 显式指定已确认截止日。

> **选指口径摘要（v480 第 6 轮）**：完整规范以《口径规约》§1/§7/§8 为准，本技能不重抄。用户可见：日频官方字段统一 T/T-1/T-2，报告只标“实际数据日YYYY-MM-DD（T-1/T-2）”，不写“回退”；旧值只是窗口内最近有效证据/代理口径，不称 T 日事实；T-1/T-2 有成交不能证明 T 日未停牌，T 日官方停牌/无成交仍明确不合格；T-2 仍无值或仅腾讯单源按资料不全/未核实处理，不硬淘汰；三态为入选/否决/资料不全，资料不全不构成否决，明确否决优先；生命周期硬事实会明确否决为“无合格ETF”，但无合格ETF≠无ETF，名单不完整不能绝对判无ETF；被剪枝候选标“未作资格判定”，不能证明绝对最大时只标“已核实候选中的最大”；同规模全序只在同口径同实际日期启动，是业务偏好不是质量保证；具体阈值、五条件顺序、全序与官方来源边界见规则。

## 目录（方案 §六 · 6 层架构）

| 文件 | 层 | 职责 |
|---|---|---|
| `config.py` | ① 配置 | token / 限流 36次2秒 / 区域路由 / 超时重试 / UTF-8 输出 |
| `contracts.py` | ② 契约 | schema 校验 + **只暴露 `reportDate`** + 降级 |
| `data_source.py` | ③ 数据 | 令牌桶 + 10 年分片 + 429 退避 + 401 降级 + cn/hk/us 路由 |
| `precompute.py` | ④ 预计算 | Parquet/JSON 双后端 + **增量缓存** + 断点续传 + 557 覆盖校验 + `warmup/coverage` CLI |
| `stats/` | ⑤ 统计 | 分位/日历/持有期/归因/相关性/财务/回测（纯函数） |
| `report.py` | ⑤ 报告 | 单文件 HTML（8 段固定版面） |
| `run.py` | ⑥ 编排 | 指数名 → 全报告 |
| `analyze.py` / `zhisu` | 入口 | 功能三：CLI 契约 + 多义列候选 |
| `run.py` | 编排 | 功能三：指数名 → 全报告 |
| `distribution.py` | 功能一 | 全指数估值分布（PE/PB/PS 五分区） |
| `screen.py` | 功能二 | 557 只批量筛选（四张清单/HTML） |
| `etf_lifecycle.py` | 功能二 | 官方公告生命周期硬筛（终止上市/清算/停牌）；证据台账在 `official_evidence/etf_lifecycle.json` |
| `official_nav.py` | 数据 | 管理人官网官方净值来源（实时官方接口 + 仓内官方原始快照，可复核 sha256）；托管人可选源如实标不可用 |
| `official_evidence/` | 证据 | 真实已取得的官方净值/公告原始快照与 manifest；不冒充官方、不伪造 |
| `atlas.py` | 合并入口 | 功能一 + 功能二一次运行 + 合并页 |
| `index_universe.py` | 入口 | 指数清单（557 条）+ 五级解析 |
| `remote_sync.py` | 运维 | 不依赖 git 的下载/发布最新程序（v78） |
| `token_restore.py` | 运维 | 私有渠道 token 恢复（v82，`IIA_TOKEN_URL`/`IIA_TOKEN_FILE`） |
| `iia/` / `serve.py` | 入口/服务 | 统一 CLI（v82）与手机浏览器报告服务（v82；v84 可选鉴权/缓存） |
| `AUTO.md` §3.5 | 契约 | 稳定入口/发布规约/回滚（版本升级不破坏客户端） |
| `docs_sync.py` | 文档 | 本地/网盘文档与 Gitee main 对齐（v88；不碰代码/token） |

## token：安全与恢复（v78 重写）

**v78 起不再有「公开仓库密文自动恢复」**：复查确认 v67–v77 的密文 + 源码公开常量
= 任何人可离线解出 token。现在的规则只有三条：

1. token 只存本机：`~/.lixinger_tokens`（一行一个，600）。**绝不进仓库、绝不上传**。
2. 新终端 / 新对话：由用户用私有渠道（密码管理器 / 私有网盘 / 平台 secret）放一次。
   `python token_pool_cli.py install` / `paste` 可辅助搬运。
3. 报 `Token权限验证错误`：先 `python preflight.py`（真请求探活）。
   若确认**订阅到期**，去理杏仁**续费**；**不要新建 token**（同一账号多颗共用订阅，一起失效）。

```bash
python preflight.py          # 真实请求探活
python token_pool_cli.py export --to-clipboard   # 手工搬到另一台机（走私有渠道）
```

## 能力边界（真假表，不含糊）

| 说法 | 真假 | 说明 |
|---|---|---|
| 输入指数名能出报告 | ✅ 真 | 需要有效 token；token 失效时走缓存降级并标注截止日 |
| Python 3.13 / 中文 Windows 能跑 | ✅ 真（v78 修） | 旧版 `analyze.py` 在 3.12+ 直接 import 崩溃、emoji 管道崩溃 |
| 无 token 也能跑通功能三合成链路 | ✅ 真（但出的是合成数据） | `analyze.py <指数> --synthetic`，报告顶部强制打「合成数据」横幅；`atlas.py` 无合成模式 |
| token 失效时能出旧报告 | ✅ 真 | `--offline` 用缓存，报告标注数据截止日 |
| token 换终端自动恢复 | ✅ 真（v82） | 私有渠道：`IIA_TOKEN_URL`/`IIA_TOKEN_FILE` → preflight 自动恢复；仓库不保存 token |
| 每天自动检查 token | ✅ 代码齐了 | `token_probe.py` + `install_probe.py`；调度要装到本机 |
| `remote_sync` 安装副本自动更新 | ✅ 真（仅限该副本） | 带 `.iia_sync.json` 的副本由 `analyze.py` 入口静默 pull；git clone 副本不会自动更新，需显式同步 |
| 财务分位一定能出 | ❌ 假 | 需 ≥21 季；不足则明确标「财务数据不足」 |
| 相邻样本可当独立样本检验 | ❌ 假 | 自相关 0.9985，名义 4545 个的有效独立只有约 18 个 |
| 归因残差≈0 说明模型准 | ❌ 假 | 是**数学闭合**，非经验发现 |
| 仓库自身会在变更后自动提交推送 | ❌ 假 | 仓库本身无文件监听或后台推送守护；需执行者运行 `remote_sync.py push`/`release.py`（外部助手可被规则要求自动执行） |
| 557 只指数一键全跑 | ✅ 真（v80） | `python precompute.py warmup --limit 0` 批量抓取；`coverage` 校验缺哪些；需 token/额度，默认只跑 3 只防误触 |

## 口径纪律（方案 §九 锁定清单 Q1–Q35 的摘要）

1. **分位** = `(秩−1)/(n−1)`，并列取平均秩，窗口 100 交易日（**扩张窗口**，不是滚动窗口）；PC估值排序为非负值在前、负值在后、同号内数值升序（`5 < 10 < -20 < -5`），负值按更高估值处理；仅当序列全为非负值时，才与 `PERCENTRANK.INC` 端点形式一致；分位不等于分区：满 100 日后，须历史分位**曾≤20% 且曾>80%**（先后不限）才进入五分区；未满足的交易日不归任何档
2. **五档** = `【0,20] (20,35] (35,65] (65,80] (80,100]`，端点归左档
3. **持有期** = 买入日 + 3N 个**自然月**，落非交易日**顺延**
4. **成交价** = **T+1 收盘 `cp`**；不设 T 日收盘对照（含未来函数）
5. **归因左端** = `cp`，**不是 `mc`**；三套恒等式并行，不合成
6. **除数项单列**，不并进基本面（十年 ≈ −58%）
7. **财务可见性** = `reportDate`，不是 `standardDate`；取 `t` 不取 `t_r`
8. **财务字段按市场映射**（规约 §9）：A 股 PE `q.ps.npatoshopc.ttm`、PB `q.bs.tetoshopc.t`，港股 PB `q.bs.tetshaoehopc.t`；A 股、港股 PS 均 `q.ps.toi.ttm`；美股未验证，沿用既有字段与受控总权益例外；不再读取旧 A 股、港股字段
9. **输出指标严格 5 项** × 均值/中位数两列；名义 N 与有效 N 同字号并排
10. **独立样本 < 30 → 标「⚠️ 仅供参考」**（长持有期必然触发，属预期行为）

## 已知待裁定项

方案内部存在若干文字与伪码/定义不严密之处，施工方**按方案文字执行并记录冲突**，不擅自改方案。
详见 `论证过程记录.md` 的「待甲方裁定」表。
