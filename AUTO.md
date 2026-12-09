<!-- 本文件由 docs_current.py 生成；版本：377 -->
# 自动化与发布

当前版本：**v377**

## 常跑

```text
python atlas.py 选指
python ci_check.py
python selfcheck.py
```

## 发布闸门

```text
ci_check.py      语法/版本/平台回归/凭据扫描
selfcheck.py     版本/文档指纹/架构完整性
docs_current.py  生成文档版本戳与路径校验
```

## 平台限制（仍然需要人的地方）

```text
WorkBuddy / 千问等平台是否可用，取决于平台是否提供执行入口。
公开仓库不自动恢复 token；IIA_TOKEN_URL / IIA_TOKEN_FILE 只能由本机私有渠道提供。
新终端可先跑 session_start.py 做版本/预检/token 状态检查。
平台仍可能需要人放一次 token；这不是代码能绕过的。
```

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
