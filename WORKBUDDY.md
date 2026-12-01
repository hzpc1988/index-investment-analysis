# WorkBuddy 工作指令（已归档）

> 本文件不再维护重复的触发词/入口说明，避免与 `SKILL.md`、`AGENTS.md` 再次漂移。
>
> 当前唯一入口说明：`SKILL.md`。
> 操作手册：`AGENTS.md`。
> 触发词唯一来源：`triggers.py`。
> 口径唯一真源：`架构论证方案.md`。

## 运行时

```text
功能一/二触发词 → python atlas.py <触发词>
单指数名称     → python analyze.py <指数>
功能二调试     → python screen.py --screen-only
功能一调试     → python distribution.py --distribution-only
```

不要在本文件追加触发词副本；改 `triggers.py`，再跑文档一致性检查。
