#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""git_credential.py —— 跨终端/跨平台/跨对话的 git 写凭证，自动取、自动装（v64）

## 为什么要这个文件

这个仓库在 push 上栽过 **四次**，每次表象都是同一句

    fatal: could not read Username for 'https://gitee.com'

而真因每次都不同（没文件 / 格式错 / 令牌过期 / 助手拿不到值，见 E61/E64/E73/E74）。
我把这四种原因分清了、写了 `publish.py` 去翻译它 —— **然后第五次还是卡住**，
因为沙箱家目录每次换会话都被清空，凭证根本不在。

`analysis-engine` 仓库早就解决过这件事，答案写在它 README 第 86 行：

> 每个对话对应独立沙箱，`~/.ssh` 与 git 凭证**不跨沙箱持久**。
> 解决方案：把 Gitee 写凭证持久化到 **Project Drive（跨对话持久）**。

我却一直在自己造轮子。这个文件就是把那条现成经验搬过来。

## 凭证放哪（三级，优先级从高到低）

| 级别 | 位置 | 谁写 | 跨什么 |
|---|---|---|---|
| ① | 环境变量 `GITEE_TOKEN` | 人/CI 临时给 | 只在本次进程 |
| ② | `~/.gitee_credential` | 本模块自动写入 | 单沙箱（换会话即失效） |
| ③ | 项目网盘 `gitee_credential.txt` | 人上传一次 | **跨终端、跨平台、跨对话** |

② 是缓存，③ 是真源。每次运行先看 ②，没有就去 ③ 拉下来装上。

## 安全边界（三条，都在代码里钉住）

1. **令牌绝不进 git**：`.gitignore` 已排除 `.gitee_credential` / `gitee_credential.txt`
   / `*_credential.txt`，`check_no_secret.py` 每次自检都扫一遍。
2. **令牌绝不进终端输出**：本模块任何打印都走 `mask()`，只显示前 4 位与长度。
3. **写盘权限 600**：`chmod 600`，同机其他用户读不到。

## 用法

```bash
python3 git_credential.py            # 体检：三级来源各是什么状态，能给出一条可照做的命令
python3 git_credential.py --install  # 从网盘拉取并装好（幂等，已有则不重复拉）
```

`install.py` 在装完仓库后会自动调一次 `--install`（静默、失败不阻断安装）。
`publish.py` 在体检阶段发现无凭证时，也会先试一次自动取，取到就继续推。

## 退出码

0 = 凭证可用（已装或本来就有）
2 = 拿不到凭证（已打印唯一一条可照做的命令）
"""
from __future__ import annotations

import secure_io

import argparse
import os
import pathlib
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

BASE = pathlib.Path(__file__).resolve().parent
CRED_FILE = pathlib.Path.home() / ".gitee_credential"

#: 设成任意非空值就**禁止**本模块自动从网盘取凭证。
#:
#: 为什么需要这个开关：测试要构造「这台机器没有凭证」的场景，
#: 而"没有凭证"和"有凭证但取不到"在外部是**看不出来的**——
#: 只要网盘通道还通着，空 HOME 也会被自动填满。
#: 依赖环境状态造场景的测试就是骰子；给它一个明确的闸门，场景才是构造出来的。
NO_AUTO_FETCH = "NO_AUTO_FETCH"
DISABLE_ENV = "INDEX_SKILL_NO_CRED_AUTOFETCH"

#: 项目网盘上凭证文件的标识。
#:
#: 只记**定位**不记**授权**：这个 file_id 指向一个 72 字节的文本，
#: 真正的授权是里面的令牌；而令牌属于你的账号，拿到 file_id 也读不出内容
#: （读取要经过网盘授权，写回要经过上传票据）。所以写进仓库是安全的，
#: 与 `.tdrive.json` 记 `dir_id` 同理。
#:
#: 换项目/换账号时：把新文件传上去，改这两行即可。
TDRIVE_FILE_ID = "QLuVvmIuZSEI"      # 项目网盘 / gitee_credential.txt
TDRIVE_PARENT = "QEyyVRuZZDHy"        # 所在目录（人工排查时好找）

OK, BAD, WARN, INFO = "✓", "✗", "⚠️ ", "·"


def mask(secret: str | None) -> str:
    """只露前 4 位与长度。任何打印都必须过这里。"""
    if not secret:
        return "(空)"
    return f"{secret[:4]}…（{len(secret)} 位）"


def parse_credential(raw: str) -> tuple[str, str] | None:
    """从 `https://user:TOKEN@gitee.com` 里拆出 (用户名, 令牌)。

    ⚠️ 必须解析，不能整串当密码 —— E64 就死在这里：71 字符的整串 URL
    被回给 git 当 password，服务端答「用户名或密码错误」，
    于是被误判成「令牌失效」，实际是格式用错。
    """
    raw = (raw or "").strip()
    if not raw:
        return None
    u = urlsplit(raw if "://" in raw else f"https://{raw}")
    if not u.username or not u.password:
        return None
    return u.username, u.password


def _auth_urlopen(req, timeout: float = 20.0):
    """复用同源 HTTPS 重定向策略，探测请求的 Authorization 不会被跨源转发。"""
    try:
        import token_restore
        opener = token_restore._build_opener()
    except Exception:                                        # noqa: BLE001
        opener = None
    if opener is not None:
        return opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def probe(username: str, token: str, timeout: int = 20) -> bool:
    """问一次 Gitee 私有接口：这个令牌到底能不能用。

    为什么不用 `git ls-remote`：公开仓库**匿名就能读**，ls-remote 会成功，
    于是假令牌畅通无阻（E74）。`/api/v5/user` 匿名必 401，才算真探测。
    """
    import base64
    # M-09 同类：凭据只在内存 HTTP header，不放进 curl/子进程 argv。
    auth = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        "https://gitee.com/api/v5/user",
        headers={"Authorization": f"Basic {auth}",
                 "User-Agent": "iia-git-credential-auth-probe/1.0"},
        method="GET",
    )
    try:
        with _auth_urlopen(req, timeout=timeout) as r:
            status = getattr(r, "status", None)
            if status is None:
                status = r.getcode()
            return int(status) == 200
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:                                    # noqa: BLE001
            pass
        return False
    except Exception:                                        # noqa: BLE001
        return False


def current() -> tuple[str | None, str]:
    """看当前这台机器能不能写。返回 (说明, 级别)。"""
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    if tok:
        user = os.environ.get("GITEE_USER", "rising-of-the-dragon").strip()
        return f"环境变量 GITEE_TOKEN（{mask(tok)}）", "env"

    if CRED_FILE.is_file():
        got = parse_credential(CRED_FILE.read_text(encoding="utf-8"))
        if got is None:
            return (f"{CRED_FILE} 存在但格式不对"
                    "（应为 https://用户名:令牌@gitee.com，冒号不能少）"), "broken"
        return (f"{CRED_FILE}（用户名 {got[0]}，令牌 {mask(got[1])}）"), "file"

    return "这台机器上没有凭证", "none"


# ---------------------------------------------------------------- 从网盘取
def fetch_from_drive() -> tuple[str, str] | None:
    """从项目网盘拉 `gitee_credential.txt`，返回 (用户名, 令牌)。

    走 MCP 的 `tdrive.file_download` / `file_upload_complete` 这条链路
    在纯 CLI 里没有直接通道（那是给助手用的工具）。所以这里分两种情况：

      · 本机是**助手会话**（`/tmp/_tdrive_cred.txt` 已由工具落盘）→ 直接读
      · 否则 → 打印「让助手执行一次」的说明，返回 None

    为什么不做成"用 cos 签名自己下"：那需要一张**下载票据**，而票据本身
    要经过网盘授权才能拿到 —— 拿它得先有授权，是循环依赖。
    这点必须说清楚，否则下一个人又会去手搓 curl（E76 就是这么栽的）。
    """
    cache = pathlib.Path("/tmp/_tdrive_cred.txt")
    if cache.is_file():
        got = parse_credential(cache.read_text(encoding="utf-8"))
        if got:
            return got
    return None


def install_from(user_token: str) -> bool:
    """把 `https://user:TOKEN@gitee.com` 写进 `~/.gitee_credential`（600）。"""
    got = parse_credential(user_token)
    if not got:
        return False
    # 家目录可能不存在（新沙箱 / 测试用临时 HOME）。pathlib 不会替你建父目录。
    try:
        CRED_FILE.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    CRED_FILE.write_text(f"https://{got[0]}:{got[1]}@gitee.com\n", encoding="utf-8")
    try:
        secure_io.harden(CRED_FILE)
    except OSError:
        pass
    return True


# ---------------------------------------------------------------- 入口
def main() -> int:
    ap = argparse.ArgumentParser(description="git 写凭证：跨终端/跨对话自动取用")
    ap.add_argument("--install", action="store_true",
                    help="从项目网盘取凭证并装好（幂等）")
    ap.add_argument("--check", action="store_true", help="只体检，不联网")
    args = ap.parse_args()

    desc, level = current()
    print(f"  {INFO} 当前凭证：{desc}")

    if level in ("env", "file"):
        # 已有凭证：验一下真伪再说话（E74：ls-remote 证明不了令牌有效）
        if level == "env":
            user = os.environ.get("GITEE_USER", "rising-of-the-dragon").strip()
            tok = os.environ["GITEE_TOKEN"].strip()
        else:
            user, tok = parse_credential(CRED_FILE.read_text(encoding="utf-8"))
        if args.check:
            return 0
        if probe(user, tok):
            print(f"  {OK} 令牌有效（已过 /api/v5/user 认证探测）")
            return 0
        print(f"  {BAD} 令牌无效或已过期")
        print("     去 https://gitee.com/profile/personal_access_tokens 重新生成，"
              "勾上 projects 权限")
        print("     然后更新项目网盘上的 gitee_credential.txt，或临时给一次：")
        print("       export GITEE_TOKEN=<新令牌>")
        return 2

    if level == "broken":
        print(f"  {BAD} 凭证文件格式不对，需要重装。下面会给唯一一条命令。")

    if not args.install:
        print("  → 加 --install 从项目网盘取一份装上（跨终端/跨对话持久的那个来源）")

    if os.environ.get(DISABLE_ENV, "").strip():
        print(f"  {INFO} 已禁用自动取（{DISABLE_ENV} 非空）")
        got = None
    else:
        got = fetch_from_drive()
    if got:
        install_from(f"https://{got[0]}:{got[1]}@gitee.com")
        print(f"  {OK} 已从项目网盘装上：{CRED_FILE}（用户名 {got[0]}，令牌 {mask(got[1])}）")
        return 0 if probe(*got) else 2

    print(f"\n  {BAD} 这台机器上取不到凭证。凭证的权威位置是**项目网盘**：")
    print(f"     目录 {TDRIVE_PARENT} / 文件 gitee_credential.txt（file_id {TDRIVE_FILE_ID}）")
    print("     让助手在当前会话里执行一次（它会调网盘的 file_download）：")
    print(f"       「从项目网盘取 {TDRIVE_FILE_ID}，存成 /tmp/_tdrive_cred.txt」")
    print("     然后重跑本命令的 --install，或者直接：")
    print(f"       echo 'https://<用户名>:<令牌>@gitee.com' > {CRED_FILE}")
    print(f"       chmod 600 {CRED_FILE}")
    print("\n   ⚠️ 不要手搓 curl 去传/取网盘对象：签名有声明顺序，手搓必失败（E76）。")
    return 2


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
