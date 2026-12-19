<!-- 本文件由 docs_current.py 生成；版本：426 -->
# AGENTS.md：开工须知

当前版本：**v426**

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
资料不全（未判定）：资料没取全，不构成否决
```

不对外输出 L0-L4。

## 硬约束

```text
不把 token 写进仓库
不伪造未核实数据
不把资料不全塞进否决
不因缺数据降门槛
```

## 本地残留清理：不设固定轮询间隔，按使用事件不定期清理（v384 起入库，v385 起全入口覆盖）

不装定时器、不用固定分钟数轮询。代码级使用事件只有三类：① 会话开场 `session_start.py`；② 用户命令行入口 `atlas.py`、`analyze.py`、`run.py`、`screen.py`、`distribution.py`、`precompute.py` 以及 `python -m iia <verb>` 统一入口，在开始前与结束（无论成功、失败还是异常）后各调用一次 `iia_cleanup.auto_cleanup(...)`；③ 手工 `python iia_cleanup.py --apply`。审计写入被忽略的 `cache/.gc/cleanup_audit.jsonl`；并发入口用仓库缓存区非阻塞文件锁串行，拿不到锁的进程跳过，由下一次事件补上。

自动清理是旁路卫生：只写 stderr 与审计，**绝不改变主分析的返回码、报告、数据、stdout 或会话就绪判定**。自动清理失败只告警并记录失败审计；手工 `--apply` 失败才以非零退出如实报告。`atlas.py` 并行拉起的 `screen.py`/`distribution.py` 子进程显式关闭各自清理，由 atlas 顶层统一做一次，不重复不并发。

```text
手工预览：python iia_cleanup.py
手工执行：python iia_cleanup.py --apply
关闭自动：IIA_NO_AUTO_CLEANUP=1（或 session_start.py --no-cleanup）
```

只清理 Gitee 不跟踪、可确认过期或无效的本地残留：官方 `cache_gc.py --apply` 的缓存回收（主缓存永不自动删）、被新完整组取代的旧报告组、根目录 `*.log`、`__pycache__`/`*.pyc`、pytest 临时目录。`.iia_sync.json`、`holdings.json`、凭据、当前最新完整报告组、主缓存永不自动删；`_sync_conflicts/` 可能是唯一回滚副本，默认保留，只有用户明确同意才可 `--purge-conflicts`。官方工具失败/警告/缺完成标志都计入失败审计且不会显示“清理完成”；未识别的额外文件只报告、不自动删，需人工确认。

## 文档

```text
口径看 架构论证方案.md
技能看 SKILL.md
版本演进看 CHANGELOG.md / 论证过程记录.md
```

本文件由 `docs_current.py` 自动生成。
