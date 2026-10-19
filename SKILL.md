---
name: index-investment-analysis
description: 指数投资分析。输入指数名称或代码，输出估值分位、五档分区持有期统计、点位涨跌归因、相关性与财务分位，生成单文件 HTML 报告。数据源理杏仁开放平台。
version: 34
---

# 指数投资分析技能

**一句话**：输入「沪深300」，得到一份含估值分位、五档持有期胜率/收益、点位涨跌归因（PE/PB/PS 三套）、相关性与财务分位的单文件 HTML 报告。

## 快速开始

**就这么敲，没有命令名**——直接打指数词本身：

```bash
沪深300        # 中文全名
000300         # 代码
hs300          # 口语简称
```

三种写法等价，随便挑。不用 `python3 run.py`，也不用 `zhisu` 前缀——
那不是给用户记的东西。

机制：仓库的 `shellhook.rc` 挂在 shell 的 `command_not_found_handler`（zsh）/
`command_not_found_handle`（bash）上，**只在命令找不到时**才被调用，所以
`ls` `git` `cd` 这些真命令永远不会被抢。不是指数词就照原样报 `command not found`
（`gti status` 打错仍照常报错），**绝不猜**。

名字不够精确（比如只打「沪深」）时，终端里会列候选让你按键选；人不在终端（管道 / CI）时
改成打印可直接复制的 `000300` 这类写法，**绝不卡住等输入**。

```bash
# 零命令开场（新环境：拉仓库 + 装 hooks + 装依赖 + 预检）
python3 bootstrap.py

# 让「敲指数词直接跑」生效（幂等，只往 rc 写一段带标记的 source；只跑一次）
python3 install_shell.py

# 底层等价写法
python3 analyze.py 沪深300

# 附加条件直接跟参数
沪深300 --from 2016-01-01
沪深300 --synthetic      # 无 token 时验证计算链路，报告强制标注「合成数据」
沪深300 --offline        # 只用已落盘缓存
```

> shell 配置没加载的场合（自动化脚本、cron），用备用写法 `zhisu 沪深300`——
> 仓库根目录自带的可执行文件，`/usr/local/bin` 里只有指向它的软链，不是安装。

## 目录（方案 §五 · 6 层架构）

| 文件 | 层 | 职责 |
|---|---|---|
| `config.py` | ① 配置 | token / 限流 36次2秒 / 区域路由 / 超时重试 / 字段白名单 |
| `contracts.py` | ② 契约 | schema 校验 + **只暴露 `reportDate`** + 降级 |
| `data_source.py` | ③ 数据 | 令牌桶 + 10 年分片 + 429 退避 + 401 降级 + cn/hk/us 路由 |
| `precompute.py` | ④ 预计算 | Parquet 分区 + 断点续传 + 557 全覆盖校验 + 脱敏归档 |
| `stats/percentile.py` | ⑤ 统计 | 扩张窗口分位（官方 INC 公式）+ 五档 + 买入区间 |
| `stats/tradingcal.py` | ⑤ 统计 | 分市场日历 + 自然月对齐（持有期） |
| `stats/stats_hold.py` | ⑤ 统计 | 持有期统计 + 有效样本 N + block bootstrap |
| `stats/attribution.py` | ⑤ 统计 | 归因（P 用 `cp`）+ 除数项单列 + 残差自检 |
| `stats/correlation.py` | ⑤ 统计 | (3-5) 四频率相关性 + Newey-West |
| `stats/fundamentals.py` | ⑤ 统计 | 财务分位（季频）+ 环比 |
| `report.py` | ⑤ 报告 | 单文件 HTML（8 段固定版面）|
| `run.py` | ⑥ 编排 | 指数名 → 全报告 |
| `analyze.py` | 入口 | `run.py` 的薄包装（方案 §0.2 定的 CLI 契约）+ 多义时列候选 |
| `index_universe.py` | 入口 | 指数清单（557 条）+ 五级降级解析 |
| `zhisu` | 入口 | 备用入口（exec 转发到 analyze.py）；首选是直接敲指数词 |
| `shellhook.rc` | 入口 | 挂到 shell 的 command_not_found 钩子，实现「敲指数词直接跑」|
| `install_shell.py` | 入口 | 幂等写入 ~/.zshrc / ~/.bashrc 的 source 段 |
| `AGENTS.md` | — | AI 开工须知：用户报名字就直接跑，不反问、不教命令 |

## 三道拦截

| 拦截 | 脚本 | 拦什么 |
|---|---|---|
| 提交前 | `precommit_check.py`（由 `githooks/pre-commit` 调） | 内容改动未升版 / 提交信息与 VERSION 不符 / 绕过检测 |
| 发布前 | `release.py` | 版本漂移 / 自检不过 / 文档闸门不过 |
| 对话开场 | `preflight.py` | 真源对齐 / 工作区 / hooks / 代码自检 / token 有效性 / **token 池能否自动换** / 引擎可用性 |

发布只有一个入口：

```bash
python3 release.py "一句话说明"
```

## token 池（v52）：让「失效立即换」真的成立

只做三件事，都是一次性的：

```bash
# ① 再建一颗：理杏仁后台「新建 Token」，粘进池子（一行一个）
echo '<新 token>' >> ~/.lixinger_tokens && chmod 600 ~/.lixinger_tokens

# ② 确认「能自动换」（它要求可用 ≥2）
python3 token_probe.py

# ③ 装每日探测（cron 或 systemd；装不上会返回 3 并给手动命令）
python3 install_probe.py
```

之后不需要再管：任何终端跑分析，第一颗失效就自动换第二颗，报告里会留一行
「token 轮换：… 返回 401，已换到 …（第 1 次）」。

跨机器搬运（三选一，都不需要记住 token）：

```bash
python3 token_pool_cli.py install            # A：写进 ~/.zshrc（只写路径，不写 token）
python3 token_pool_cli.py export --to-clipboard   # B：粘到另一台机执行
python3 token_pool_cli.py copy               # C：复制去存密码管理器
python3 token_pool_cli.py paste < 粘回来的文件    # C：搬回本机
```

## 能力边界（真假表，不含糊）

| 说法 | 真假 | 说明 |
|---|---|---|
| 输入指数名能出报告 | ✅ 真 | 需要有效 token；token 失效时走缓存降级并标注截止日 |
| 无 token 也能跑通全链路 | ✅ 真（但出的是合成数据） | `--synthetic`，报告顶部强制打「合成数据」横幅 |
| token 失效时能出旧报告 | ✅ 真 | `--offline` 用缓存，报告标注数据截止日 |
| token 失效时自动换下一颗 | ✅ 真（v52） | 401 即换、重试一次、落死亡名单、记进报告。**前提：池里有两颗活的** |
| 池里只有一颗也能自动换 | ❌ 假 | 没有第二颗就没有可换的对象；此时明确报「池子太小」并告知写哪个文件 |
| 每天自动检查 token | ✅ 代码齐了 | `token_probe.py` + `install_probe.py`；**调度要装到本机**，装不上返回 3 |
| 财务分位一定能出 | ❌ 假 | 需 ≥21 季；不足则明确标「财务数据不足」，**不用短样本硬算** |
| 相邻样本可当独立样本检验 | ❌ 假 | 自相关 0.9985，名义 4545 个的有效独立只有约 18 个 |
| 归因残差≈0 说明模型准 | ❌ 假 | 是**数学闭合**，非经验发现 |
| 变更后自动同步到 Gitee | ❌ 假 | 无文件监听、无 CI runner；必须人工敲 `release.py` |
| 基准日/基点能自动取 | ❌ 假 | 接口无此字段（E28），须人工补录并标注来源 |

## 口径纪律（方案 §八 锁定清单 Q1–Q35 的摘要）

1. **分位** = `(秩−1)/(n−1)`，并列取平均秩，窗口 100 交易日，等价 `PERCENTRANK.INC`
2. **五档** = `【0,20] (20,35] (35,65] (65,80] (80,100]`，端点归左档
3. **持有期** = 买入日 + 3N 个**自然月**，落非交易日**顺延**
4. **成交价** = **T+1 收盘 `cp`**；不设 T 日收盘对照（含未来函数）
5. **归因左端** = `cp`，**不是 `mc`**；三套恒等式并行，不合成
6. **除数项单列**，不并进基本面（十年 ≈ −58%）
7. **财务可见性** = `reportDate`，不是 `standardDate`；取 `t` 不取 `t_r`
8. **财务字段只有 3 个**：`npatshaoehopc.ttm` / `tetshaoehopc.t` / `toi.ttm`
9. **输出指标严格 5 项** × 均值/中位数两列；名义 N 与有效独立 N **同字号并排**
10. **独立样本 < 30 → 标「⚠️ 仅供参考」**（长持有期必然触发，属预期行为）

## 已知待裁定项

方案内部存在若干文字与伪码/定义不严密之处，施工方**按方案文字执行并记录冲突**，不擅自改方案。
详见 `论证过程记录.md` 的「待甲方裁定」表。
