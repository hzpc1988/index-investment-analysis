<!-- 本文件由 docs_current.py 生成；版本：422 -->
# 指数投资分析

当前版本：**v422**

唯一入口：

```text
python atlas.py 选指
```

## 产物

```text
reports_screen/<日期>/选指报告_<日期>.html
reports_distribution/<日期>/估值分布_<日期>.html
reports_atlas/<日期>/估值分布与选指报告_<日期>.html
```

## 换机 / 新终端安装（v390）

Windows DSH：`setup.ps1` 是零 Python 引导器。先自动发现可用的 Python >=3.9（不改已有环境）；找不到才把官方 python.org 的 3.13.1 embeddable 包按固定 SHA-256 校验后解压到 DSH 可读的私有 `.iia_runtime\python313`（不改 PATH/注册表），随后由它调用仓库官方 `remote_sync.py install` 从 Gitee 逐文件校验安装。可选 `-LixingerTokenFile` 只从本机私有文件导入理杏仁 token，不接受命令行明文、绝不进仓库。Linux/macOS 用 `setup.sh`，支持发现 `python3/python3.13/3.12/3.11/3.10/3.9/python`，仍要求系统已有 Python（不擅自改系统）。Gitee 写令牌只在需要发布代码的机器配置；只读使用终端不需要。

合并报告默认是**单文件**，不依赖旁边的子报告。

## 当前口径

```text
可投候选：全部硬条件通过
否决：有明确失败原因
资料不全（未判定）：资料没取全，不构成否决
PC估值排序：非负值在前，负值在后，同号内升序；
负值按更高估值处理。
```

## 文档分工

```text
SKILL.md                 技能触发与输出约束
架构论证方案.md          口径唯一权威源
数字口径与数字审计.md    数字定义与审计规则
AGENTS.md                AI 开工须知
AUTO.md                  自动化/发布/回归
CHANGELOG.md             历史版本记录
论证过程记录.md          历史论证记录
```

README、AGENTS、AUTO、TOKEN 由 `docs_current.py` 自动生成；  
不要在生成文件里手写版本号或报告路径。
