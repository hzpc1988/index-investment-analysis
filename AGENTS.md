<!-- 本文件由 docs_current.py 生成；版本：377 -->
# AGENTS.md：开工须知

当前版本：**v377**

## 用户说“选指”

```text
python atlas.py 选指
```

一次生成：

```text
reports_screen/<日期>/选指报告_<日期>.html
reports_distribution/<日期>/估值分布_<日期>.html
reports_atlas/<日期>/估值分布与选指报告_<日期>.html
```

## 报告口径

```text
可投候选：全部硬条件通过
否决：有明确失败原因
未判定：数据不足，不构成否决
```

不对外输出 L0-L4。

## 硬约束

```text
不把 token 写进仓库
不伪造未核实数据
不把未判定塞进否决
不因缺数据降门槛
```

## 文档

```text
口径看 架构论证方案.md
技能看 SKILL.md
版本演进看 CHANGELOG.md / 论证过程记录.md
```

本文件由 `docs_current.py` 自动生成。
