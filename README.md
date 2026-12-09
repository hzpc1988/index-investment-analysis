<!-- 本文件由 docs_current.py 生成；版本：377 -->
# 指数投资分析

当前版本：**v377**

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

合并报告默认是**单文件**，不依赖旁边的子报告。

## 当前口径

```text
可投候选 / 否决 / 未判定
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
