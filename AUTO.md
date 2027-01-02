<!-- 本文件由 docs_current.py 生成；版本：502 -->
# 自动化与发布

当前版本：**v502**

## 常跑

```text
python analyze.py 沪深300
python atlas.py 选指
python install.py            # 首次安装 / 手动更新（唯一安装更新实现）
python ci_check.py --quick   # 静态门禁：语法/版本/文档/版本锁/凭据
python selfcheck.py          # 显式整套自动测试
python iia_cleanup.py [--apply]   # 显式维护清理
```

## 安装与更新

首次安装：Windows 用 `setup.ps1`，Linux/macOS 用 `setup.sh`；两者只负责引导并准备 `install.py` 与 `remote_sync.py`，统一调用 `install.py --dest`。已有环境手动更新统一执行 `python install.py`。
分析入口不自动拉取、不自动更新；不存在 Git 钩子、会话启动自检或 shell 自动拉取。

## 本地卫生维护

分析入口不清理；清理只由 `python iia_cleanup.py --apply` 执行。清理范围包括缓存、被取代的旧报告、日志、字节码、仓库外 pytest 会话临时目录，以及未被保留中封存报告引用的 `.iia_traces` 目录。测试临时目录不属于证据；`.iia_traces` 中被当前封存报告引用的原始证据不删。`_sync_conflicts/` 默认保留。

## 发布闸门

```text
ci_check.py --quick  静态门禁：语法/版本/文档指纹/版本锁/凭据扫描
selfcheck.py --static  版本/manifest/文档/架构/凭据（不跑测试）
selfcheck.py         整套自动测试 + 静态检查
release.py           发布：修改版本前完整自检一次；同步后只做静态校验
docs_current.py      生成文档版本戳与路径校验
```

CI 只做一次静态门禁；完整测试只在 Linux+Python3.11、Windows+Python3.13、macOS+Python3.13 三套代表环境运行。

## 平台限制

```text
公开仓库不保存 token；IIA_TOKEN_URL / IIA_TOKEN_FILE 只能由本机私有渠道提供。
分析入口发现缺少 token 时最多自动尝试一次恢复；无私有来源时直接报错。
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
README.md / AGENTS.md / AUTO.md / TOKEN-恢复指引.md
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
