# 版本一致性、更新与回退

## 结论

- **更新**：走 `release.py` / `release.sync_version()`，版本五载体同步 + 重写 `version_lock.json`；
- **回退**：必须整体恢复 `VERSION`、`manifest.json`、`SKILL.md`、方案/记录、代码和 `version_lock.json`；
- **部分回退**（只改 VERSION、只拉旧代码、只换文档）会被 `version_consistency.py --check` 拒绝；
- **CI**：`ci_check.py` 每次完整跑都会检查版本锁。

## 版本载体（必须五处一致）

| 载体 | 检查 |
|---|---|
| `VERSION` | 整数版本 |
| `manifest.json` | `version` |
| `SKILL.md` | frontmatter `version:` |
| `指数投资分析Skill方案.md` | `**版本 N**` |
| `论证过程记录.md` | `**版本 N**` |

`manifest.docs_sha256` 还必须等于当前两份文档的合并指纹。

## 版本锁

`version_lock.json` 记录：

```json
{
  "version": 151,
  "docs_sha256": "...",
  "code_sha256": "...",
  "note": "回退时必须整体恢复 ..."
}
```

`code_sha256` 覆盖除 `cache/`、测试临时目录、凭据和 lock 自身之外的所有代码/配置/文档。

## 正确更新

```bash
python release.py "说明"
# 或仅版本同步：
python release.sync_version(152)
python version_consistency.py --write
```

`release.sync_version()` 已自动调用 `--write`；手工改版本后必须再跑一次 `--write`。

## 正确回退

1. 从发布包/远端历史取出**同一版本的全部文件**；
2. 覆盖 `VERSION`、`manifest.json`、`SKILL.md`、两份文档、全部代码、`version_lock.json`；
3. 跑：

```bash
python version_consistency.py --check
python ci_check.py --full
```

任一步失败 → 这次回退不完整，不得对外声称已回退。

## 为什么不能只回退一部分

- 只回退代码：代码树哈希与 lock 不符；
- 只回退 VERSION：五载体不一致；
- 只回退文档：docs 指纹不符；
- 只回退 lock：代码/文档哈希不符。

这是“可检测的原子性”，不是口头的“保证一致”。

## 缓存

`cache/` 是运行数据，不纳入版本锁；回退代码不要求回退缓存。
