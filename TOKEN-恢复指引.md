# 换终端 / 换对话窗口时，token 怎么回来

> v67 起，**不需要再手工粘 token**。除非网盘那份被你删了。

## 正常情况下

```bash
cd <仓库目录>
./setup.sh          # 装好之后，预检会自己发现池子空并去恢复
```

预检输出里看到这一行，就说明它自己搞定了：

```
✅  E1 理杏仁 token   本机原本为空，已从网盘秘密箱自动恢复（…）
```

## 如果自动恢复没成功

秘密箱在项目网盘上，文件名 `lixinger_bundle.json`，`file_id = QkKDSwizCABb`。
两步：

1. 把这个文件下载到本机（任何方式都行），存成 `/tmp/lixinger_bundle.json`
2. 一条命令：

```bash
python3 keystore.py --load-bundle
```

成功的输出长这样：

```
✓ （bundle v2，239 字节密文）已从网盘恢复 1 颗 → ~/.lixinger_secrets（600）
  主密钥已还原到 ~/.lixinger_key（600）；token_pool 直接可用
```

然后验证：

```bash
python3 token_probe.py
```

## 想看当前是什么状态

```bash
python3 keystore.py --status
```

会告诉你：本机有几颗、主密钥在不在、引导密钥从哪来、网盘落地文件在不在。

## 池里只有一颗怎么办

**先看清楚：这通常什么都不用做。**

`可用 1 / 共 1` 只说明池里一颗，不说明它坏了。先用真实请求确认：

```bash
python3 preflight.py     # 会真的发一次请求；E1 显示「真实请求通过」就是好的
```

如果确实是**订阅到期**（报 `Token权限验证错误`）：

- 正确处理：去 [理杏仁](https://www.lixinger.com) **续费订阅**，token 会自动恢复可用。
- ❌ **不要新建 token**。理杏仁是订阅制，官方条款原文「在有效期内将不限制使用您购买的API」——
  到期是**账号层面**的事，同一账号的多颗 token **共用一份订阅**，再建一颗会一起失效。
  v52–v74 一直教人「再建一颗当备胎」，v75 已推翻：那是让人白跑一趟。

## 换机器 / 开新对话，token 会自己回来（v76）

不需要搬文件、不需要粘贴。启动时若本机一颗都没有，会自动：

1. 读 gitee 上的 `vault/lixinger.enc`（**公开仓库，匿名可读**，不需要任何凭证）
2. 用源码派生的引导密钥解密
3. 落 `~/.lixinger_secrets`（权限 600）

**v76 之前这一步会失败**，而且报的错看起来像「token 失效」，实际是死循环：
读密文要求凭证 → 新沙箱没有凭证 → 读不到密文 → 恢复失败 → 报「token 权限验证错误」
→ 于是又让人粘一次 token。用户反复被问 token 的根源就在这里，现已修掉并加了两条回归锁住。

自检：

```bash
python3 gitee_vault.py --status    # vault_reachable 应为 HTTP 200
```

## ⚠️ 必须知道的一条

密文里**连主密钥一起装着**，这是为了让新终端不需要额外搬钥匙。
代价：网盘泄漏 = token 泄漏。挡在前面的只有引导密钥。

引导密钥取值顺序：

1. 环境变量 `IIA_BOOT_KEY`（最安全，不落盘）
2. `~/.lixinger_boot`
3. **源码里的公开常量**（兜底，让零配置的新机器也能恢复）

要真保密，就在每台机器上设一次 `IIA_BOOT_KEY`，再重新 `--save`。

## 相关文件

| 文件 | 位置 | 干什么 |
|---|---|---|
| `keystore.py` | 仓库 | 加解密、打包解包、`--save/--load/--load-bundle/--status` |
| `token_pool.py` | 仓库 | 轮换、死亡名单、五个候选来源 |
| `~/.lixinger_tokens` | 本机 600 | 明文池（一行一个） |
| `~/.lixinger_secrets` | 本机 600 | 恢复后的镜像，`token_pool` 直接读它 |
| `~/.lixinger_key` | 本机 600 | 主密钥（已包含在密文里） |
| `~/.lixinger_boot` | 本机 600 | 引导密钥（可选） |
| `lixinger_bundle.json` | 项目网盘 | 加密包裹，跨终端就靠它 |
