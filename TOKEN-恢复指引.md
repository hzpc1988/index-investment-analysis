<!-- 本文件由 docs_current.py 生成；版本：443 -->
# Token 恢复指引

当前版本：**v443**

## 原则

```text
token 只放本机私有文件
绝不写入仓库
绝不提交到公开仓库
```

## 本机已有 token

```text
python preflight.py
python analyze.py 沪深300
```

## 新终端

```text
1. 从私有渠道取得 token
2. 写入本机 ~/.lixinger_tokens
3. python preflight.py
4. python token_probe.py
```

## 仓库不保存

```text
不保存 token 密文
不保存可派生密钥
不保存恢复用公开常量
```

本文件由 `docs_current.py` 自动生成。
