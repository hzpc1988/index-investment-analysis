<!-- 本文件由 docs_current.py 生成；版本：384 -->
# AGENTS.md：开工须知

当前版本：**v384**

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

## 本地残留清理（v384 起由入口自动执行）

`atlas.py`、`analyze.py` 作为命令行入口结束时（无论成功或异常），以及 `session_start.py` 开场时，都会在收尾强制调用 `iia_cleanup.auto_cleanup(...)`，真正执行本地卫生清理并把审计写入被忽略的 `cache/.gc/cleanup_audit.jsonl`。这是代码级收尾，不依赖 AI 是否记得手工敲命令。

```text
手工预览：python iia_cleanup.py
手工执行：python iia_cleanup.py --apply
关闭自动：IIA_NO_AUTO_CLEANUP=1（或 session_start.py --no-cleanup）
```

只清理 Gitee 不跟踪、可确认过期或无效的本地残留：官方 `cache_gc.py --apply` 的缓存回收（主缓存永不自动删）、被新完整组取代的旧报告组、根目录 `*.log`、`__pycache__`/`*.pyc`、pytest 临时目录。`.iia_sync.json`、`holdings.json`、凭据、当前最新完整报告组、主缓存永不自动删；`_sync_conflicts/` 可能是唯一回滚副本，默认保留，只有用户明确同意才可 `--purge-conflicts`。清理失败（含官方工具警告）时退出码非零，不得说成“清理完成”；未识别的额外文件只报告、不自动删，需人工确认。

## 文档

```text
口径看 架构论证方案.md
技能看 SKILL.md
版本演进看 CHANGELOG.md / 论证过程记录.md
```

本文件由 `docs_current.py` 自动生成。
