<!-- 本文件由 docs_current.py 生成；版本：495 -->
# Token 恢复指引

当前版本：**v495**

## 原则

```text
token 只放本机私有文件
绝不写入仓库
绝不提交到公开仓库
```

## 本机已有 token

```text
python analyze.py 沪深300
```

## 新终端 / 缺 token

```text
1. 从私有渠道取得 token，写入本机 ~/.lixinger_tokens（一行一个）
2. 或将 token 放在本机私有文件并设置 IIA_TOKEN_FILE；也可用 IIA_TOKEN_URL（可选 IIA_TOKEN_HEADER）
3. 分析入口发现缺少 token 时会自动尝试恢复一次；成功继续，失败直接报错
```

不再提供单独的 token 恢复、导入或探活命令；恢复与探活逻辑只在分析/安装内部使用。

## 仓库不保存

```text
不保存 token 密文
不保存可派生密钥
不保存恢复用公开常量
```

本文件由 `docs_current.py` 自动生成。
