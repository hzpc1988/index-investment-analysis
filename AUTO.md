# 全自动会话开场（AUTO）· v83

> 目标：**新对话 / 新终端 / 新沙箱，尽量零手动。**
> 一条命令：`python session_start.py`（或 `python -m iia` 之前先跑它）。

## 1. 各平台能做到什么（诚实矩阵）

| 平台/场景 | 程序自动更新 | token 自动恢复 | 需要人做什么 |
|---|---|---|---|
| 本机 Windows / macOS / Linux（有 Python） | ✅ `remote_sync`/`session_start`；**入口自更新**（直接输指数名也会先拉最新，v85） | ✅ 本机 token 文件已存在（一次配置后长期有效） | 无 |
| 同一机器新对话（DSH / 本地 IDE） | ✅ | ✅ | 无 |
| 换新电脑 | ✅ 匿名下载 | ⚠️ 需一次私有渠道配置（见 §2） | 一次性 |
| WorkBuddy 等隔离容器（**看不到本机 `~`**） | ✅ 容器内可下载 | ✅ 若平台支持「项目网盘/文件下载」或环境变量；**否则每个新沙箱一次粘贴** | 一次性上传/配置，之后自动 |
| 千问等纯云沙箱 | ✅ | ⚠️ 同上：取决于平台是否给环境变量/私有文件通道 | 一次性 |
| 手机/平板纯浏览器 | — | — | 用 `serve.py` 由电脑/NAS 出报告 |

**结论**：仓库侧已经做到「能自动的都自动」；唯一无法由仓库代码绕过的是
**平台是否提供持久私有通道（环境变量/项目网盘/secret）**——这属于平台能力，不是仓库 bug。

## 2. 一次性配置（之后零手动）

### 2.1 私有 token（推荐顺序）

1. **环境变量/secret（最优先）**：平台支持就设 `IIA_TOKEN_URL=https://私有地址/token.txt`
   （可选 `IIA_TOKEN_HEADER`），或直接把 `LIXINGER_TOKEN` 注入环境。
2. **项目网盘（WorkBuddy 等）**：
   - 本机导出：`python token_restore.py --export lixinger_token.txt`（从本机 token 导出，一行纯 token）
   - 把这个文件上传到你的项目网盘（私有，**不要放公开仓库**）；记下目录/文件名。
   - 给 AI 的开场指令（可写进平台自定义指令/AGENTS）：
     > 会话开场先跑 `python session_start.py`；若提示缺 token，而你有项目网盘/文件下载工具，
     > 请下载 `lixinger_token.txt` 到临时路径，再跑 `python token_restore.py --from-file <路径>`，
     > 然后重跑 `python session_start.py`。没有这类工具才向我要一次 token。
3. **本机私有文件**：`IIA_TOKEN_FILE=D:\private\token.txt`（挂载盘/跨进程）。
4. **都没有**：让用户贴一次 token，AI 写入 `~/.lixinger_tokens`（一行纯 token）。

> 安全：仓库**永远不保存 token**；URL/文件都在你的私有侧；扫描器会拦明文提交。

### 2.2 私有写权限（要自动发布程序版本时）

- 平台支持环境变量：设 `GITEE_TOKEN`（Gitee 私人令牌，`projects` 权限）。
- 或项目网盘放 `gitee_credential.txt`（一行 `https://用户名:令牌@gitee.com`），
  由 AI 在需要发布时下载后导出为环境变量（不要写进仓库）。
- 发布：`python remote_sync.py push -m "说明" --branch main`（或推分支让人核验）。

## 2.5 入口自更新（v85，防「AI 忘了开场」）

只要这份副本是 `remote_sync` 安装/更新出来的（目录里有 `.iia_sync.json`）：
用户直接输入指数名 → `analyze.py` 会**先静默 pull 最新版**，版本变了自动重载再跑。
`--offline` / `--help` 不会触发；`IIA_SKIP_AUTOUPDATE=1` 可关闭。
（git clone 的开发副本没有同步状态，不会被动更新——避免吃掉本地改动。）

## 2.6 文档一致性（v88，WorkBuddy 网盘旧文档问题）

唯一真源是 Gitee `main`；项目网盘只能当镜像/备份。任何平台拿到旧文档时：

```bash
python docs_sync.py --status     # 看本地文档/程序版本是否落后（不写文件）
python docs_sync.py --pull --build  # 拉最新 md 并重建 html（旧文件自动 *.bak_vN 备份）
```

然后把生成的 `架构论证方案.md/.html`、`论证过程记录.md/.html` 用平台网盘工具上传替换旧版。
`docs_sync.py` 不碰代码、不碰 token、不改 VERSION。

## 3. 开场协议（给任何 AI 的固定动作）

```text
1) python session_start.py
   · 程序自动对齐（remote_sync，无 git）
   · token 缺失时尝试 IIA_TOKEN_FILE / IIA_TOKEN_URL
   · 跑 preflight（真实探活 token / 版本 / 引擎）
2) 若输出「未就绪」且缺 token：
   · 平台有网盘/文件下载 → 下载 lixinger_token.txt → python token_restore.py --from-file <路径>
   · 平台有 secret/环境变量 → 设 IIA_TOKEN_URL 或 LIXINGER_TOKEN
   · 都没有 → 向用户要**一次** token，写入 ~/.lixinger_tokens
3) 就绪后：用户报指数名 → 直接 analyze（不要反问）
4) 需要发布时：下载 gitee_credential.txt（私有渠道）→ 设 GITEE_TOKEN → remote_sync.py push
```

## 3.5 版本升级契约（为什么流程不会因 v92、v93… 失效）

客户端脚本**从不写死版本号**，只做一件事：本地 `<->` Gitee `main` 比较/拉取。
所以版本无限升级，流程不变。要保持这套机制长期有效，只需守住这几条：

1. **稳定入口不许改名**（这是事实上的兼容契约）：
   `setup.sh` / `remote_sync.py pull` / `session_start.py` / `docs_sync.py` /
   `analyze.py` / `VERSION` / `main` 分支。改它们必须同时改所有客户端说明与测试。
2. **发布只走脚本**：`python release.py "说明"` 或 `python bump_version.py --next`，
   禁止手改 `VERSION`（`precommit_check.py`/`ci_check.py` 会拦三方不一致）。
3. **任何版本先过闸门**：`ci_check.py`（语法/版本/49 条平台回归/凭据扫描）+
   `selfcheck.py`（版本三方一致/文档指纹/架构完整性）。坏版本进不了 main。
4. **谁发布、谁校验**：WorkBuddy/DSH 任何一方都可以发布，但必须用上面脚本并过闸门；
   同一时间只让一处发布，其他处只 `pull`。
5. **回滚路径**：`python remote_sync.py install --dest <dir> --ref <旧sha>`；
   或 Gitee 直接 revert 提交（main 是唯一仲裁）。
6. **新人/新沙箱**：`setup.sh` → `session_start.py`，不需要知道当前是 v 几。
   版本号只用来「比较是否一致」，不用来「决定怎么跑」。

## 4. 仍然需要人的地方（不粉饰）

- 理杏仁**订阅续费**（接口无到期日，续费只能人去后台）；
- 平台**首次**注入 secret / 上传私有文件（平台不提供通道时，每个新沙箱一次粘贴）；
- Gitee 写 token 的生成/轮换（安全要求，不能由代码自举）；
- 公网部署 `serve.py` 需要自己加反向代理与鉴权。
