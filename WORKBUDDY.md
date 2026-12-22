<!-- 本文件由 docs_current.py 生成；版本：478 -->
# WorkBuddy 工作指令

当前版本：**v478**

> 本文件由 `docs_current.py` 从 `VERSION`、`triggers.py` 与现行入口自动生成，随发布更新。
> 平台固定提示词只负责调度；具体路由、校验和汇报以下面这份仓库现行契约为准。

## 唯一路由

- 用户只报**指数名或代码**：`python analyze.py <原词>`。
- 用户报下面任一功能触发词：`python atlas.py <原词>`；必须同时生成估值分布、选指报告与合并页，**不要单独调用 screen.py 或 distribution.py**。

<!-- docs_current:triggers:start -->
功能一触发词：
`全指数估值分布` / `估值分布` / `低估指数占比` / `低估占比` / `低估分布` / `高估指数占比` / `高估占比` / `高估分布` / `低估高估指数占比`

功能二触发词：
`选指数` / `选指` / `选基金` / `选基` / `选ETF` / `筛选指数` / `筛选基金` / `筛选ETF` / `可投ETF` / `可投指数` / `可投基金` / `低估指数` / `低估ETF` / `低估基金` / `低估指数基金`
<!-- docs_current:triggers:end -->

## 每次开工（自动跟随仓库最新版）

1. 只认本项目仓库；不存在时用 `setup.ps1`（Windows）或 `setup.sh`（Linux/macOS）/`remote_sync.py install` 安装。
2. 每次先运行固定总开关：`python workbuddy_gate.py`；若已从项目网盘下载私有 token 临时文件，则用 `python workbuddy_gate.py --token-file <路径>`。若 `python` 不存在改用 `python3`；Windows 由 `setup.ps1` 安装的私有解释器在仓库父目录，用 `..\.iia_runtime\python313\python.exe workbuddy_gate.py`。它顺序执行更新、刷新技能副本、发布校验、可选token恢复、预检；**返回0才可继续，非0立即停止并报告原始错误**。不要绕过总开关只跑其中一步；不要用 `git reset --hard`，不要在 Windows 上要求 `curl | bash`。
3. 读取本文件、`SKILL.md`、`VERSION`、`指数投资分析口径规约：定义-判定-应用-验证.md`、`指数投资分析Skill方案.md`；版本号由仓库自动维护，不写死旧门槛。
4. 只做当前触发的功能；功能三未触发时，“最新分位与有效N”写“不适用（本次未运行功能三）”，不得编造。
5. 运行 `atlas.py` 或分析港股前，再运行 `python token_probe.py --area hk`（或总开关 `--hk`）；403 就明确报“当前 token 无港股日频额度”并停止港股计算，不用旧缓存冒充实时。

## 汇报契约

- 必须报：数据截止日、报告日期、是否降级/缓存、功能一各指标分母、功能二四类计数（总数/入选/否决/未判定）、实际产出的报告绝对路径。
- 只有实际运行了功能三，才报最新分位与有效 N。
- 未判定不得混入否决；旧缓存不得冒充实时；不得编造数据；校验失败不得运行残缺版本。
- 与另一执行端比较时须核对：同一仓库、同一 VERSION、同一数据截止日、同一 token 权限范围、同一报告日期；不一致就说明差异。

业务口径最终以 `指数投资分析口径规约：定义-判定-应用-验证.md` 为准，系统实现与运行以 `指数投资分析Skill方案.md` 为准，技能路由以 `SKILL.md` 和 `triggers.py` 为准。
