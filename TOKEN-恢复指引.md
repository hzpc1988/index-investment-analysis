# 换终端 / 换对话窗口时，token 怎么回来（v78 重写）

> **一句话**：v78 起不再提供「公开仓库自动恢复」。token 是**本机私有文件**，
> 新终端由人用私有渠道放一次，之后这台机器就长期可用。
> 这不是退步，是安全修复：旧方案（公开仓库密文 + 源码公开常量）已实测可被任何人解出并冒用。

## 正常情况：本机已有 token

```bash
python preflight.py        # 会真的发一次请求，显示「真实请求通过」即正常
python analyze.py 沪深300
```

## 新终端 / 新对话 / 家目录被清空

1. 从你的私有渠道（密码管理器 / 自己的私有网盘 / 平台 secret）取到 token；
2. 写入本机文件（一行一个）：
   - Linux/macOS：`~/.lixinger_tokens`
   - Windows：`C:\Users\<你>\.lixinger_tokens`
   - 或者其它工具约定的 `~/.lixinger/token.json`（`{"token": "..."}`，v78 起也识别）
3. 验证：

```bash
python preflight.py
python token_probe.py     # 逐颗真请求，报几颗活
```

4. 多台机器之间搬运（不走公开仓库）：

```bash
python token_pool_cli.py export --to-clipboard   # 在旧机器上导出到剪贴板/文件
python token_pool_cli.py paste < 文件            # 在新机器上粘贴导入
```

## 如果报「Token权限验证错误」

先分清是**订阅到期**还是 token 失效：

- 去 [理杏仁](https://www.lixinger.com) 后台看订阅有效期；
- **订阅到期 → 续费**，token 会自动恢复可用；
- ❌ **不要新建 token**：理杏仁是订阅制，同一账号的多颗 token 共用一份订阅，
  到期会一起失效。v52–v74 一直教人「再建一颗当备胎」，v75 已推翻，v78 保留这条更正。

## 安全红线

| 必须 | 绝不许 |
|---|---|
| token 只存本机 600 文件 | 写进仓库任何文件、提交、上传公开网盘 |
| 只走私有渠道换机 | 把 token 贴进公开 issue/仓库 |
| 怀疑泄漏就立即作废重发 | 把「加密密文」当安全——v67–v77 已证明会翻车 |

## 相关文件

| 文件 | 位置 | 干什么 |
|---|---|---|
| `token_pool.py` | 仓库 | 轮换、死亡名单、候选来源（**只读本机**） |
| `token_pool_cli.py` | 仓库 | 跨机器搬运（export/paste，走剪贴板/文件） |
| `token_probe.py` | 仓库 | 真请求探活；`install_probe.py` 挂每日调度 |
| `keystore.py` | 仓库 | 可选：用 `IIA_BOOT_KEY` 自己保管密文（**v78 默认 fail-closed**） |
| `~/.lixinger_tokens` | 本机 600 | 明文池（一行一个） |
| `~/.lixinger/token.json` | 本机 | 其它工具格式，v78 起纳入读取候选 |
