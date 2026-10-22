# 指数投资分析技能 · 架构方案与代码库

本仓库是**唯一权威源（Single Source of Truth）**。任何对话、任何终端拿到的都必须是这一份。
唯一真源 = Gitee 远程仓库 `main` 分支（公开，可匿名 HTTPS 拉取）。

## 一句话说清

| 动作 | 命令 | 是否需要凭证 |
|---|---|---|
| **新终端（还没仓库）** | `curl -fsSL https://gitee.com/rising-of-the-dragon/index-investment-analysis/raw/main/setup.sh \| bash` | ❌ 不需要（仓库公开） |
| 已有仓库、只想对齐 | `python3 bootstrap.py` | ❌ |
| 每次新对话开头 | `python3 preflight.py` | ❌ |
| 跑分析 | `沪深300`（或 `./zhisu 沪深300`） | 需要 `~/.lixinger_tokens` |
| 改完方案/代码发布 | `python3 release.py "说明"` | ✅ 需要写权限（token） |

> 第一条是 v55 补的。v54 及以前，这张表的第一行是「跑 `bootstrap.py`」——
> 而 `bootstrap.py` 就在仓库里，**对一个还没有仓库的人来说，那条命令根本敲不了**。
> 用户 2026-10-19 19:31 就是在这一步卡住，然后被反问「怎么获取数据」（§4.3 L9）。

## 目录结构

```
index-investment-analysis/
├── VERSION                  # 版本号唯一真源（纯整数一行）
├── manifest.json            # 自描述：版本/入口/不变量清单/未完成项
├── 架构论证方案.md / .html    # 口径权威源（唯一的"方案"）
├── 论证过程记录.md / .html    # 演进过程、被推翻的结论、答疑
├── CHANGELOG.md             # release.py 自动追加
│
├── analyze.py               # 分析入口（当前占位，P0 未实现）
├── stats/                    # 统计层（纯函数，可单测）
│   ├── percentile.py        #   分位 + 五档分区
│   └── test_stats.py        #   73 条回归
│
├── release.py               # 唯一发布入口（升版→校验→网盘→CHANGELOG→commit→push）
├── precommit_check.py       # 提交前强制校验（hook 核心）
├── githooks/                # pre-commit / pre-push（随仓库跟踪）
├── install_hooks.py         # hook 一键部署（core.hooksPath）
├── bootstrap.py             # 新终端一键初始化（零凭证）
├── preflight.py             # 任务启动自检（A–F 六项三态）
├── selfcheck.py             # 代码自检（无网络无票据）
├── sync.py                  # 方案文档发布闸门（上传网盘 + confirm + 落库核对）
├── verify_remote.py         # 落库核对：以 dir_list 为准比字节数（PUT 200 ≠ 发对了）
├── check_no_secret.py       # 凭据明文扫描（UUID / token= / Authorization 三类）
├── token_pool.py            # token 池：401 → 标记失效 → 换下一个（§4.3 L7）
├── token_probe.py           # 每日探测：逐颗真请求，报「几颗活 / 能不能换」（§4.3 L8）
├── token_pool_cli.py        # 跨终端搬运：install / export / copy / paste（§4.3 L1）
├── install_probe.py         # 把每日探测挂到 cron 或 systemd（装不上返回 3）
├── gsync.py                 # 轻量 git 助手（status/handoff/pull）
└── 复核证据/                 # 口径实测脚本（E1–E50 的来源）
```

## 三道拦截，堵死"改了 A 漏了 B"

1. **`release.py` 自身闸门**：自检不过 / 文档闸门不过 → 不提交
2. **`precommit_check.py`**（经 `githooks/pre-commit`、`pre-push`）：
   **内容文件有改动但 `VERSION` 没升 → 拒绝提交**。
   内容清单用 `git ls-files` 动态判定，**不手写名单**（手写必漏，这是历史教训）。
3. **`install_hooks.py`**：`core.hooksPath` 指向仓库内 `githooks/`，换终端不失效。

已验证：手工 `git commit` 不带升版 → 被拦，HEAD 不动。

## 能力边界（不夸大的部分）

| 说法 | 真假 |
|---|---|
| 任何终端一条 curl 即就绪 | ✅ 真（v55 起，`setup.sh`；之前那句「`bootstrap.py` 一次即就绪」是**假**的，因为它要求你先有仓库） |
| token 自动跟到新终端 | ❌ 假：凭据是本地文件，不随仓库走。新机器要手工粘一次（`setup.sh` 会检查并给命令） |
| 内容改动不升版提交不上去 | ✅ 真（hook 物理拦截） |
| 改了文件就自动飘到远端 | ❌ 假：**无文件监听、无 CI runner**，必须敲 `release.py` |
| Gitee 变更能反向驱动本环境 | ❌ 假：只能 `bootstrap.py --pull-only` 主动拉 |
| 现在输入指数名就能出报告 | ❌ 假：`analyze.py` 是占位，`preflight.py` 会报 ❌ |
| 上传返回 200 就等于网盘上是这一份 | ❌ 假：v49 就出过网盘留旧对象、终端全绿的事（§4.3 L6）。**唯一可信源是 `dir_list`** |
| token 明文进不了仓库 | ✅ 真（v48 起，`check_no_secret.py` 双闸门拦） |
| token 失效时自动换下一颗 | ✅ 真（v52 起，`token_pool` + 401 即换）。**前提：池里有两颗活的** |
| 池里只有一颗也能自动换 | ❌ 假：没有第二颗就没有可换的对象。**v75 更正原因**：不是「池子太小」，是订阅制下没有「换」这回事——到期就续费 |
| 换台机器 / 开新对话要重新给 token | ❌ **假（v76 修）**：家目录被清空时启动自动从 gitee 读密文解密，零配置恢复。修之前确实会失败，根因见 §5.2 |
| 不用你管，每天自己查 token | ✅ 代码有了（`token_probe.py`）；**调度要装到你的机器上**，装不上时 `install_probe.py` 返回 3，不假装成功 |

> 能保证的是「坏东西进不了仓库/网盘」，不能保证「无人值守自动发生」。
> 另一句：**「看起来成功了」是最贵的失败**——PUT 200、终端全勾、日志无错，都可能不对。
> 第三句（v75 改）：**「有第二颗就自动换」是真的，但「去建第二颗」是错的**——
> 理杏仁是订阅制，同账号多颗 token 共用一份订阅，到期一起失效。到期就续费。

## 口径纪律

- 所有口径只认 `架构论证方案.md`；**代码与它冲突时改代码**。
- 改方案 = 口径变更，必须走 `release.py` 升版 + 更新记录。
- `selfcheck.py` 检查 **VERSION / manifest / 方案正文 / 记录** 四方一致，不一致即失败。

## 版本号

唯一权威源：`VERSION`（根目录，纯整数）。
`release.py` 负责同步到 manifest、方案第 3 行、尾注、记录版本表；`selfcheck.py` 负责验收。
# test
