# 指数投资分析技能 · 架构方案与代码库

本仓库是**唯一权威源（Single Source of Truth）**：任何对话、任何终端、任何平台拿到的都必须是这一份。
唯一真源 = Gitee 远程仓库 `main` 分支（公开，可匿名 HTTPS 读取）。

> **v78 安全修订（2026-10-22，务请先读）**
>
> 复查确认：v67–v77 把理杏仁 token 密文提交在**公开仓库**，解密密钥又可由源码里的
> 公开常量派生 —— 等于把 token 对全网公开。三组专家已独立复现，且用解出的 token
> 成功通过鉴权。
>
> 本版处置：① 已删除 `vault/` 密文与公开常量兜底；② 恢复链改为 fail-closed；
> ③ 令牌需重新生成（旧 token 必须到理杏仁后台作废）；④ token 只落本机
> `~/.lixinger_tokens`，**绝不再进仓库**。详见 `TOKEN-恢复指引.md`。

## 一句话说清

| 动作 | 命令 | 需要什么 |
|---|---|---|
| **新终端（Linux/macOS，有 bash）** | `curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/setup.sh \| bash` | Python 3.9+ |
| **新终端（Windows，无需 git）** | `powershell -ExecutionPolicy Bypass -File setup.ps1`（先下载本仓 `setup.ps1`） | Python 3.9+ |
| **任意环境：只走 HTTP、不装 git** | `python remote_sync.py install --dest <目录>` | Python 3.9+ |
| **已有仓库、对齐最新程序** | `python remote_sync.py pull` 或 `zhisu --sync` | 无 |
| **每次新对话/新终端开头** | `python session_start.py`（对齐 + token 恢复 + 预检一条龙） | 无（token 走私有渠道） |
| **直接输入指数名** | `python analyze.py 沪深300`（v85 起：安装副本会先静默自更新再跑） | token |
| 只看预检 | `python preflight.py` | 无 |
| **跑分析** | `沪深300`（POSIX）或 `zhisu 沪深300` / `python analyze.py 沪深300` | 本机有 token |
| **没有 token 时验证链路** | `python analyze.py 沪深300 --synthetic` | 无 |
| **统一入口** | `python -m iia analyze 沪深300`（也可 `preflight/sync/batch/ci/release`） | 同对应命令 |
| **发布修复** | `python remote_sync.py push -m "说明" --branch <分支>` | Gitee 写 token |

> Windows 没有 `command_not_found` 钩子，「裸敲指数词」不成立；用 `zhisu.cmd`（已随仓库提供）。
> 这不是缺陷，是平台差异——文档不再假装它能跨过去。

## 目录结构（v78 已瘦身：提交体积 10.08MB → 约 1.5MB（139 → 67 文件，-85%））

```
index-investment-analysis/
├── VERSION                  # 版本号唯一真源（纯整数一行）
├── manifest.json            # 自描述：版本/入口/不变量清单/未完成项
├── SKILL.md                 # 跨平台技能清单（frontmatter 的 version 由 release.py 同步）
├── AGENTS.md                # 给 AI 执行者的开工须知
├── 架构论证方案.md           # 口径权威源（HTML 由 build_html.py 本地生成，不入库）
├── 论证过程记录.md           # 演进过程、被推翻的结论、答疑
├── CHANGELOG.md             # release.py 自动追加
│
├── analyze.py               # 分析入口（薄包装 + 多义列候选）
├── run.py                   # 编排层：指数名 → 全报告
├── distribution.py          # 功能一：全指数估值分布（557 只，PE/PB/PS 五分区占比）
├── screen.py                # 功能二：557 只批量筛选（四张清单/HTML）
├── config.py                # ① 配置：token / 限流 / 区域路由 / 输出编码
├── contracts.py             # ② 契约：schema 校验 + 只暴露 reportDate + 降级
├── data_source.py           # ③ 数据：令牌桶 + 10 年分片 + 429 退避 + 401 降级
├── precompute.py            # ④ 预计算：Parquet/JSON 双后端 + 断点续传 + 覆盖校验
├── stats/                   # ⑤ 统计层（纯函数，可单测）
│   ├── percentile.py        #   分位 + 五档分区
│   ├── tradingcal.py        #   分市场日历 + 自然月对齐
│   ├── stats_hold.py        #   持有期统计 + 有效样本 N + block bootstrap
│   ├── attribution.py       #   归因（P 用 cp）+ 除数项单列 + 残差自检
│   ├── correlation.py       #   四频率相关性 + Newey-West
│   ├── fundamentals.py      #   财务分位（季频）+ 环比
│   ├── backtest.py          #   纪律回测引擎（只产事实）
│   └── criteria.py          #   功能二条件 4/5（低区样本/窄窗/连续 2 季）
├── report.py / report_backtest.py   # ⑤ 报告层（单文件 HTML）
├── index_universe.py        # 指数清单（557 条）+ 五级解析
├── remote_sync.py           # v78：不依赖 git 的「下载/发布最新程序」通道
├── setup.sh / setup.ps1     # 新终端一条命令就绪（POSIX / Windows）
├── zhisu / zhisu.cmd        # 备用入口（POSIX / Windows）
├── release.py / precommit_check.py / selfcheck.py / preflight.py
├── githooks/                # pre-commit / pre-push（随仓库跟踪）
├── install*.py / bootstrap.py / git_credential.py / token_*.py
└── stats/test_*.py          # 回归测试（test_platform.py 是 v78 新增的平台回归）
```

**已移出仓库**（历史可查 `论证过程记录.md`）：`cache/`（8.0MB 数据快照）、
`复核证据/`（一次性实测脚本）、`*.html`（由 md 生成）、`_tree.json` 与若干一次性脚本。
缓存/报告本就不该进版本库：它们是运行产物，不是源码。

## 跨终端 / 跨平台：能做到什么，做不到什么（v78 诚实版）

| 场景 | 结论 | 机制 / 边界 |
|---|---|---|
| 电脑（Windows/macOS/Linux） | ✅ 全套 | Python 3.9+；`remote_sync.py` 下载程序；`zhisu`/`analyze.py` 出报告 |
| 同一台机器换对话 | ✅ 全套 | 程序与 token 都在本机；DSH 工作区跨会话保留 |
| 换电脑 | ✅ 程序自动对齐；token 需一次性配置 | `remote_sync.py pull` 匿名拉取并校验 sha；token 由用户用私有渠道放到新机 |
| 手机 / 平板（有 Python 环境） | ⚠️ 部分 | 可跑 `analyze.py`，但没有 shell 钩子；报告需自行打开 |
| 手机 / 平板（纯浏览器） | ✅ 有条件（v82） | 电脑/NAS 上 `python serve.py`，手机浏览器打开 `http://<电脑IP>:8765/`；默认只监听 127.0.0.1，`--host 0.0.0.0` 才开局域网（**无鉴权，勿公网**） |
| WorkBuddy / CodeBuddy / 千问 / DSH 等 AI 平台 | ⚠️ 有条件 | 平台支持 SKILL.md/AGENTS.md 装载 + 能执行 Python 时可用；纯聊天窗口不行 |
| 全自动上传最新程序 | ✅ 有凭据时 | `remote_sync.py push`（Gitee contents API，无需 git） |
| 全自动下载最新程序 | ✅ 无条件 | `remote_sync.py pull` / `--sync` / `preflight.py` 均可触发 |
| 无人值守定时同步 | ⚠️ 需装调度 | `remote_sync.py autosync-install` 给命令；本脚本只保证可执行 |

## 三道拦截（v78 修了两处「假绿」）

1. `release.py` 自身闸门：自检不过 / 文档闸门不过 → 不提交。
2. `precommit_check.py`（`githooks/`）：**无 git 时明确失败并返回非 0**（旧版会静默放行）；
   内容文件有改动但 `VERSION` 没升 → 拒绝提交。
3. `install_hooks.py`：`core.hooksPath` 指向仓库内 `githooks/`，换终端不失效。

## 能力边界（不夸大的部分）

| 说法 | 真假 |
|---|---|
| 任何终端一条 curl 即就绪 | ✅ 真（POSIX；Windows 用 `setup.ps1`；无 git 也能装） |
| 新沙箱零手动 token | ⚠️ 平台依赖（见 `AUTO.md`）：有项目网盘/secret 时可全自动；没有私有通道的纯聊天平台，每个新沙箱粘贴一次不可避免 |
| 换台机器 / 开新对话要重新给 token | ⚠️ 默认要（安全代价）；**v82 起可自动**：把 token 放你的私有位置，设 `IIA_TOKEN_URL=https://…`（或 `IIA_TOKEN_FILE=…`），新终端 `preflight.py` 自动恢复——仓库不保存 token |
| token 失效时自动换下一颗 | ✅ 有第二颗时真；订阅到期时无效（到期就续费，别重建 token） |
| 内容改动不升版提交不上去 | ✅ 真（hook 拦截；无 git 时闸门直接拒绝） |
| 改了文件就自动飘到远端 | ❌ 假：无文件监听、无 CI runner，必须 `remote_sync.py push` 或 `release.py` |
| 现在输入指数名就能出报告 | ✅ 真（Python 3.12+/3.13 已修；真实数据需有效 token；无 token 用 `--synthetic`） |
| 上传返回 200 就等于网盘上是这一份 | ❌ 假：旧文档同步链仍以 `dir_list` 为准；程序发布以 `remote_sync` 回读 sha 为准 |
| token 明文进不了仓库 | ✅ 真（`check_no_secret.py` 双闸门 + v78 修了无 git 时的静默放行与否定词绕过） |
| 557 只指数一键全跑 | ✅ 有入口（v80）：`python precompute.py warmup --kind both --limit 0`；需有效 token + 额度 + 数小时（4456 次调用），默认 `--limit 3` 防误触；`coverage` 可查缺哪些 |
| 缓存每次都要重拉全量 | ❌ 假（v81）：日频走**增量缓存**，只补最后一天之后的尾巴；缓存文件带 sha256 sidecar，被改动会被披露 |
| 分位是「近 100 交易日滚动分位」 | ❌ 假：实际是**自数据起点扩张分位**（方案原文如此）；报告旧文案已纠正为「扩张窗口」 |
| 满 100 日就一定进五分区 | ❌ 假（v100）：满 100 日后还须历史分位**曾≤20% 且曾>80%**；未满足时显示「未进入分区」，不计入任何档统计 |

## 口径纪律

- 所有口径只认 `架构论证方案.md`；**代码与它冲突时改代码**。
- 改方案 = 口径变更，必须走 `release.py` 升版 + 更新记录。
- `selfcheck.py` 检查 VERSION / manifest / SKILL.md / 方案 / 记录 的一致性。

## 版本号

唯一权威源：`VERSION`（根目录，纯整数）。
`release.py` 负责同步到 manifest、SKILL.md frontmatter、方案第 3 行、尾注、记录版本表；
`selfcheck.py` 负责验收。手工 `echo > VERSION` 会漏掉后几处，用 `bump_version.py`。

## 开发与回归

```bash
python -m pytest stats/test_platform.py -q   # 跨平台/结论单位/路由/安全/缓存回归（22 条）
python -m pytest stats -q                    # 全量（需要可写临时目录；沙箱里部分用例会因环境失败）
python -m compileall -q .                    # 语法检查
python precompute.py coverage                # 557 缓存覆盖校验（缺哪个指数）
python precompute.py warmup --limit 3        # 批量抓取试跑（--limit 0 = 全部 557；需 token）
python ci_check.py --quick                   # 跨平台本地闸门（无需 git；提交前跑）
pre-commit install                           # 可选：把 quick 闸门 + ruff 装成 git 钩子
python -m iia analyze 沪深300 --no-emoji     # 老终端/日志采集：ASCII 标记替代 emoji
python ci_check.py                           # 完整闸门（CI 同款：语法/版本/回归/凭据）
```

CI：`.github/workflows/ci.yml`（GitHub）与 `.workflow/ci.yml`（Gitee Go，需在仓库「流水线」页启用一次）。

全自动开场：`python session_start.py`；平台/私有通道差异见 `AUTO.md`。
版本升级契约（为什么流程不会随版本失效）：见 `AUTO.md` §3.5；任何版本先过 `ci_check.py`。
文档一致性：`python docs_sync.py --status`（本地 vs Gitee main）；`--pull --build` 拉最新并重建 HTML。
安全/历史：`docs/HISTORY_AND_PRIVACY.md`（历史清理、转私有、发布前自查清单）。
手机/平板：在电脑/NAS 上跑 `python serve.py`（默认 `127.0.0.1:8765`），手机浏览器访问即可；服务默认无鉴权（只限本机/局域网）；v84 起可用 `--auth-token` / `IIA_SERVE_TOKEN` 开启鉴权，公网还需 HTTPS 反代。

数据源限制（官方接口硬约束）：单次时间跨度 ≤10 年（超了 403，需分段）；财务 TTM 早期有空洞；
跟踪基金仅 6 个字段（无规模/费率/跟踪误差）。**指数不可直接交易，历史统计不构成投资建议。**
