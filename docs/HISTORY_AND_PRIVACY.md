# 仓库历史清理与私有化建议（v84，Phase C 收尾）

> 背景：v67–v77 曾把理杏仁 token 密文提交进**公开仓库**（v78 已删密文、改 fail-closed，
> 用户已轮换 token）。旧 token 已作废后，历史里的旧密文**无利用价值**；但若你对公网
> 洁净度有要求，可按下面处理。**以下操作需要能执行 git 的本机/CI，本仓库代码不做历史改写。**

## 1. 先判断要不要做

| 情况 | 建议 |
|---|---|
| 旧 token 已作废、且仓库无其他敏感历史 | 可选：保持现状即可（密文已无价值） |
| 仓库曾被 fork / 有镜像 / 搜索引擎快照 | 建议：仓库转私有，或按 §2 清理历史后重新公开 |
| 只想以后不再犯 | 已由 v78 的安全修复 + v84 的检查覆盖（见 README 安全边界） |

## 2. 历史清理（需要 git + 强制推送权限）

```bash
# 方式 A：git filter-repo（推荐）
pip install git-filter-repo
git clone --mirror https://gitee.com/<owner>/<repo>.git repo.git
cd repo.git
git filter-repo --path vault --invert-paths --force
git push --force --mirror

# 方式 B：BFG
java -jar bfg.jar --delete-folders vault repo.git
```

⚠️ 强制推送会重写所有提交哈希；协作者需重新 clone。操作前先备份/打 tag。
另外：Gitee 的 Pull Request / Issue 评论、fork、搜索引擎缓存**不会被 git 重写覆盖**，
彻底洁净只能「删库重建 + 转私有」。

## 3. 仓库转私有（更彻底）

Gitee 仓库 → 管理 → 仓库设置 → 「开源/私有」切换。转私有后：
- 匿名 `remote_sync pull` 将失效（新终端需带 token 或改用安装包）；
- 本仓库的跨终端分发链路（`remote_sync` 匿名下载）需要相应改成带凭据下载；
- 若仍要公开代码，建议：**代码公开、数据/凭据私有**（本项目当前就是这一模式）。

## 4. 安全清单（发布前自查）

- [ ] `python ci_check.py` 全绿（含凭据扫描）
- [ ] `git log -S "a860"` / `git grep` 确认无旧 token 前缀残留
- [ ] 本机 `~/.lixinger_tokens`、`.gitee_credential` 未被提交
- [ ] `vault/`、`cache/`、`reports/` 不在版本库（.gitignore 已覆盖）
- [ ] 旧 token 已在理杏仁后台作废
