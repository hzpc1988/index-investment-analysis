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

`可用 1 / 共 1；「失效立即换」不成立` —— 这颗一死就没有备用的。

去 [理杏仁](https://www.lixinger.com) 用户中心再建一颗，追加到 `~/.lixinger_tokens`
（一行一个），然后 `python3 keystore.py --save` 更新网盘那份。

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
