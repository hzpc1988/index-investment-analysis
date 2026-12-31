<!-- 本文件由 docs_current.py 生成；版本：489 -->
# 自动化与发布

当前版本：**v489**

## 常跑

```text
python atlas.py 选指
python ci_check.py
python selfcheck.py
python iia_cleanup.py            # 本地残留清理：默认只读预览；--apply 才执行
```

## 零 Python 换机引导（v390，Windows）

```text
powershell -ExecutionPolicy Bypass -File setup.ps1 [-Dest <DSH可读目录>] [-LixingerTokenFile <私有token文件>]
```

`setup.ps1` 先发现已有 Python；缺失才从 python.org 下载固定版本 embeddable ZIP，校验 SHA-256 后解到私有运行目录，仅把本项目安装目录加入该私有 Python 的 `._pth`，不写 PATH/注册表/文件关联。随后用仓库官方 `remote_sync.py install`（HTTPS + blob SHA）安装。Gitee 写令牌仅发布机需要；理杏仁 token 必须由用户从本机私有渠道提供，公开仓库不能代为生成或下发。POSIX `setup.sh` 只增强已有 Python 发现，不会自动安装系统 Python。

安装完成后自动运行只读 `onboarding_check.py` 并给出换机提醒：Gitee 写令牌缺失只提示“要发布代码才需配置”；理杏仁 token 缺失提醒私密配置、真实探测失败提醒更新令牌或检查订阅续费、有效则确认。提醒只读，不修改配置、不打印令牌、不阻止安装与使用；可用 `python onboarding_check.py [--json]` 随时复查。

## 本地卫生维护（v487 职责收口）

```text
分析入口：不清理（atlas.py / analyze.py / run.py / screen.py / distribution.py / precompute.py / python -m iia）
会话开场：默认不清理；session_start.py --cleanup 显式 opt-in
维护命令：python iia_cleanup.py [--apply]
并发保护：缓存区文件锁非阻塞；拿不到锁的进程跳过
不影响主功能：分析入口不再触碰本地清理；显式维护失败如实非零退出并写审计
```

清理策略全部在 `iia_cleanup.py`：缓存只走官方 `cache_gc.py --apply`（默认阈值，主缓存永不自动删）；`hygiene.py` 只做轻量卫生与轻量验封，旧封签报告按保留策略成为清理候选，删前再轻量复验；删除根目录 `*.log`、字节码缓存、pytest 临时目录；未知/未认证文件只报告不删。`_sync_conflicts/` 默认永不自动删，只有用户明确同意后才可 `--purge-conflicts`。每次 `--apply` 追加审计记录到被忽略的 `cache/.gc/cleanup_audit.jsonl`（可用 `IIA_CLEANUP_AUDIT` 改路径；不提交到 Gitee）。`IIA_NO_AUTO_CLEANUP=1` 保留兼容；清理不改变任何 Gitee 跟踪文件。

## 发布闸门

```text
ci_check.py      语法/版本/文档指纹/版本锁/全量回归/凭据扫描
selfcheck.py     版本/全量回归/架构完整性/凭据明文/注册副本
docs_current.py  生成文档版本戳与路径校验
```

## 平台限制（仍然需要人的地方）

```text
WorkBuddy / 千问等平台是否可用，取决于平台是否提供执行入口。
公开仓库不自动恢复 token；IIA_TOKEN_URL / IIA_TOKEN_FILE 只能由本机私有渠道提供。
新终端可先跑 session_start.py 做版本/预检/token 状态检查。
平台仍可能需要人放一次 token；这不是代码能绕过的。
```

## 关键文档的自动同步与漂移闸门

```text
SKILL.md 触发词块 ← triggers.py 的唯一清单，docs_current.py --write 自动重写
指数投资分析Skill方案.md 运行事实块 ← stats/criteria.py、stats/percentile.py、screen.py、atlas.py、run.py
docs_current.py --check → 生成文档、自动块、版本日期、旧口径/旧文件名残留一并校验
release.sync_version() → 真实升版时同步刷新方案首尾注与记录版本行的日期；同版本重复同步保持字节幂等
```

行为或报告协议变更时，维护者须同步代码、测试与独立审计的预期；CI 会拦截已登记的漂移事实，不允许带着旧数值、旧路径或旧日期发布。

## 文档

```text
README.md / AGENTS.md / AUTO.md / TOKEN-恢复指引.md / WORKBUDDY.md
由 docs_current.py 在版本升级时自动重写。
```

历史文档不自动改写：

```text
CHANGELOG.md
论证过程记录.md
```

## 红线

```text
不提交 token
不跳过 CI
不改历史记录冒充当前口径
```
