#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gitee 仓库当「开关台」：跨终端、跨沙箱、跨对话的配置真源（v73，v74 并入主仓库）。

## 为什么是 gitee，而不是网盘、不是本地文件

用户原话：「开关不能放在 gitee 上面吗，全自动管理，可借鉴 绩优成长股深度分析仓库」。

`analysis-engine` 的做法给了答案，但它自己留了个尾巴：
写凭证的权威位置是 **Project Drive**，靠 AI 每次新对话开头 `tdrive.file_download` 拉回来。
也就是说「谁能拉」依赖 AI 这个环节——**AI 没跑，凭证就回不来**。

gitee 仓库换掉的就是这一个环节：

    一次 HTTP GET（带 token）→ 拿回全部凭证 → 不需要 git、不需要 clone、
    不需要 AI 在场、不需要家目录里预先有任何文件。

本模块已实测（2026-10-22）：
    · 单次 API 读回     → 260 ms
    · 覆盖写开关        → HTTP 200，sha 变化
    · 建仓库            → HTTP 201
    · 全新克隆 + 零本地凭证 + 只给 GITEE_TOKEN → 自动恢复并取到 30 条真实数据

## 三个「开关」分别放在哪（这是理解的钥匙）

用户说的「开关」，实际混了不同的事，必须拆开：

| 开关 | 语义 | 放哪 | 为什么 |
|---|---|---|---|
| ① 引导 token | 「凭什么有权读配置」 | 终端环境变量 `GITEE_TOKEN` | **鸡生蛋**：读配置本身要凭证，这个凭证不可能放进被读的仓库里。放环境变量是唯一自洽的位置 |
| ② 配置内容 | 「用哪几颗理杏仁 token」 | 主仓库 `vault/lixinger.enc` | 这是本模块解决的部分 |
| ③ 行为开关 | 「要不要自动换、换几颗」 | 主仓库 `vault/switch.json` | 想关掉自动换，改一个文件即生效，不用改代码 |

## ⚠️ 安全边界（v74 重新写，因为 v73 那段已经不成立）

v73 写的是「仓库是 private，匿名 401」。**并入主仓库后这句话不成立了**——
`index-investment-analysis` 是公开仓库。

所以现在的准确表述是：

- 密文 `vault/lixinger.enc` **任何人都能下载**，包括不看源码的人。
- 解它的密钥**由公开源码派生**（`keystore.boot_key()` 的兜底常量）。
  也就是说：**拿到本仓库源码 + 密文的人，可以解出理杏仁 token。**
- 这不是疏忽，是用户明确选的取舍：「跨终端零配置自动恢复」和「密文抗公开」
  两者不可兼得，选了前者。
- 想再上一道锁：设 `IIA_BOOT_KEY` 环境变量后重新 `--push`，
  此后只有知道该值的人能解（源码里的兜底常量就失效了）。代价是
  **新终端必须也有这个环境变量**，否则恢复不了——等于把「零配置」还回去一部分。

v73 那次「全新克隆 + 只给 GITEE_TOKEN → 自动恢复」的验证是**真的**，
v74 又用真正的干净克隆复验过一遍（清掉 `~/.lixinger_key` / `~/.lixinger_boot` /
`~/.lixinger_secrets`，只给 `GITEE_TOKEN`，取到 30 条真实数据）。
v74 只修了一处小毛病：箱子里归档的主密钥原来是本地随机数，与实际解密用的
`boot_key()` 不是同一个，导致 `load()` 说「主密钥已还原」但还原出来的与箱子不符。
现在两者恒等。

## 拿不到配置时的行为

**绝不阻断**任何流程，只返回 `None` 并说清原因。
这是刻意的：读配置失败不该让一次本来能跑的分析跑不起来。

## 用法

    python3 gitee_vault.py --status     # 看当前能不能读、读到了什么（不打印 token）
    python3 gitee_vault.py --pull       # 手动拉一次，落成 token_pool 能读的镜像
    python3 gitee_vault.py --push       # 把本机现有的 token 封箱后推到 gitee
    python3 gitee_vault.py --off        # 关掉自动换（写 switch.json）
    python3 gitee_vault.py --on         # 打开

代码里只需要一处调用：`pull_into_shadow()`，放在凭证解析的最前面。
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent

#: 配置真源。**就是主仓库本身**，不再单独开仓库。
#:
#: v74 改：用户原话「新建那么多仓库，有必要吗？新建仓库的内容整合到
#: index-investment-analysis 仓库中，然后删除。拖泥带水，乱七八糟」。
#: 这条批评是对的——为了放两个小文件（一个开关、一份密文）另开一个仓库，
#: 代价是多一个要记住的名字、多一次权限配置、多一个会失效的东西。
#: 放进主仓库后，「哪份代码配哪份配置」这件事天然对齐：同一个 commit。
#:
#: 前提是密文必须**能被源码派生解开**（否则新终端解不开）。这一条由
#: `keystore.pack()` 保证：主密钥固定由 `boot_key()` 派生，不再随机生成。
#: 详见 keystore.pack 的说明与 架构论证方案 §7.5c。
VAULT_REPO = "rising-of-the-dragon/index-investment-analysis"
#: 两个文件都放在仓库的 `vault/` 子目录，避免和代码混在一起。
SWITCH_PATH = "vault/switch.json"
BLOCK_PATH = "vault/lixinger.enc"

#: ① 引导 token 的环境变量名。沿用 `~/.gitee_credential` 的既有约定，不新造概念。
GITEE_ENV = "GITEE_TOKEN"
GITEE_CRED = pathlib.Path.home() / ".gitee_credential"

#: 单次请求超时。设 8 秒：跨终端冷启动时这一步不该拖住整个流程，
#: 超时就当「这轮拿不到」，让后面的本地候选继续工作。
TIMEOUT = 8.0

#: ⚠️ v78：公开仓库密文恢复默认**关闭**。
#:
#: v67–v77 的实现把 token 密文提交进公开仓库，密钥又可由源码常量派生，
#: 等于把 token 公开（2026-10-22 三组独立复现并实测可鉴权）。
#: 现在只有显式设置 IIA_ALLOW_PUBLIC_VAULT=1（且密文所在仓库已改为私有）
#: 才允许拉取；默认 fail-closed，并给出正确做法。
PUBLIC_VAULT_ENABLED = os.environ.get("IIA_ALLOW_PUBLIC_VAULT", "").strip() == "1"


def _token() -> tuple[str, str]:
    """返回 (gitee token, 来源说明)。没有就返回 ("", 原因)。"""
    tok = os.environ.get(GITEE_ENV, "").strip()
    if tok:
        return tok, f"环境变量 {GITEE_ENV}"
    # 兼容既有格式 https://user:TOKEN@gitee.com/...
    if GITEE_CRED.is_file():
        raw = GITEE_CRED.read_text(encoding="utf-8").strip()
        u = urllib.parse.urlsplit(raw if "://" in raw else f"https://{raw}")
        if u.password:
            return u.password, f"{GITEE_CRED}（已解析）"
    return "", f"{GITEE_ENV} 未设，{GITEE_CRED} 也不可用"


def _write(path: str, tok: str, content: bytes, message: str) -> tuple[bool, str]:
    """写一个文件，**自动区分新建与覆盖**。

    ⚠️ 这半行是实测出来的，不是查文档抄的（2026-10-22）：
      空仓库里第一次写文件必须用 **POST**（`/contents/<path>` 新建）；
      文件已存在时必须用 **PUT** 并带上旧 `sha`。
      一开始我用「一律 PUT + 有 sha 才带」——
      文件不存在时 PUT 不带 sha，gitee 回 `400 {"messages":["sha is missing"]}`，
      而 400 又不在我原来只判 `200/201` 的分支里，于是表现为「推失败」。
      **两个方法搞反的代价，就是「第一次永远失败、第二次永远成功」这类灵异现象。**
    """
    url = f"https://gitee.com/api/v5/repos/{VAULT_REPO}/contents/{path}"
    code, obj = _api(path, tok)
    sha = obj.get("sha") if isinstance(obj, dict) else None
    body = {"access_token": tok,
            "content": base64.b64encode(content).decode(),
            "message": message}
    method = "POST"
    if sha:
        method = "PUT"
        body["sha"] = sha
    data = urllib.parse.urlencode(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        urllib.request.urlopen(req, timeout=TIMEOUT).read()
        return True, f"{method} ok（sha={'有' if sha else '无'}）"
    except urllib.error.HTTPError as e:
        return False, f"{method} 失败 HTTP {e.code}：{e.read()[:200].decode('utf-8', 'replace')}"
    except Exception as e:                                   # noqa: BLE001
        return False, f"{method} 失败：{e}"


def _api(path: str, tok: str, method: str = "GET",
         body: dict | None = None, *, allow_anonymous: bool = False) -> tuple[int, dict | bytes]:
    """打一次 gitee API。返回 (HTTP 码, 解析后的 json 或原始字节)。

    `allow_anonymous=True` 时**不带 `access_token` 参数**（读公开仓库用）。
    默认 False，写操作（PUT/POST）必须带凭证，不受影响。
    """
    url = f"https://gitee.com/api/v5/repos/{VAULT_REPO}/contents/{path}"
    q = {"access_token": tok} if tok else {}
    data = None
    if method == "GET":
        if q:
            url += "?" + urllib.parse.urlencode(q)
    else:
        data = urllib.parse.urlencode({**q, **(body or {})}).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        raw = urllib.request.urlopen(req, timeout=TIMEOUT).read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:                                   # noqa: BLE001
        return -1, str(e).encode()
    try:
        return 200, json.loads(raw)
    except Exception:                                        # noqa: BLE001
        return 200, raw


def get_blob(path: str) -> tuple[bytes | None, str]:
    """读一个文件。返回 (内容 | None, 说明)。

    ⚠️ v76：**先匿名读，读不到才用凭证**。

    这一条是本仓库最严重的一个循环依赖，也是用户反复骂「跨对话还要我提醒 TOKEN」
    的真正病根（不是 token 失效，是恢复链压根没启动）：

        新沙箱 → 家目录被清空 → 没有 token
              → 想从 gitee 拉密文 → `get_blob()` 要求凭证
              → 没有凭证 → 返回「没有引导凭证」→ 恢复失败
              → 分析脚本报「token 权限验证错误」→ 让人再粘一次 token

    而那个密文所在的仓库**本来就是公开的**：实测匿名
    `GET /repos/.../contents/vault/lixinger.enc` 返回 200、239 字节。
    也就是说「必须带 token」这条限制**从来就没有必要**，它只把事情锁死了。

    为什么公开仓库还加密文：v74 的决定是「零配置自动恢复 > 密文抗公开」
    （密钥由公开源码派生）。既然读者本来就能下到密文，读它也就不该再要凭证。

    返回值第二项从「gitee 私有仓库 …」改为如实区分匿名/带凭证，
    因为这两条路失败时的排查方向完全不同。
    """
    # ① 匿名读：公开仓库走这条，零配置的新机器因此能自愈
    code, obj = _api(path, "", allow_anonymous=True)
    how = "匿名"
    if code == 404:
        return None, f"仓库或文件不存在（404）：{VAULT_REPO}/{path}"
    if code == 200 and isinstance(obj, dict) and "content" in obj:
        return base64.b64decode(obj["content"]), f"gitee 公开仓库 {VAULT_REPO}/{path}（{how}）"

    # ② 匿名读不到（私有化 / 改名 / 限流）→ 再用凭证重试一次
    #    这条路是为「将来真把仓库转私有」留的，不是主路径。
    tok, src = _token()
    if not tok:
        return None, (f"匿名读失败（HTTP {code}）且没有引导凭证（{src}）"
                      f"—— 若仓库已转私有，需设 GITEE_TOKEN 或放 ~/.gitee_credential")
    code2, obj2 = _api(path, tok)
    how = f"凭证 {src}"
    if code2 == 401:
        return None, f"引导凭证被拒（401）—— {src} 里的 token 可能已吊销"
    if code2 == 404:
        return None, f"仓库或文件不存在（404）：{VAULT_REPO}/{path}"
    if code2 != 200:
        return None, f"读失败（HTTP {code2}）"
    if not isinstance(obj2, dict) or "content" not in obj2:
        return None, "返回体不含 content（可能是空文件）"
    return base64.b64decode(obj2["content"]), f"gitee 仓库 {VAULT_REPO}/{path}（{how}）"


def read_switch() -> dict:
    """读行为开关。读不到时返回**默认全开**——不是全关。

    为什么不安全的默认值是「全开」：开关的用途是「想关掉时能立刻关」，
    不是「出事时自动全关」。若默认全关，一次网络抖动就会让自动换静默停摆，
    而静默停摆正是 E93 那类「看起来好好的、其实没在工作」的来源。
    """
    raw, why = get_blob(SWITCH_PATH)
    if raw is None:
        return {"auto_rotate": True, "_source": why, "_default": True}
    try:
        d = json.loads(raw)
        d["_source"] = f"gitee {SWITCH_PATH}"
        d["_default"] = False
        return d
    except Exception as e:                                   # noqa: BLE001
        return {"auto_rotate": True, "_source": f"{SWITCH_PATH} 解析失败：{e}", "_default": True}


def pull_into_shadow(force: bool = False) -> tuple[bool, str]:
    # v78 安全修订：默认禁用公开仓库恢复（理由见 PUBLIC_VAULT_ENABLED）。
    if not PUBLIC_VAULT_ENABLED:
        return False, ("公开仓库密文恢复已禁用（v78 安全修订）：vault/lixinger.enc "
                       "已从仓库移除，避免任何人凭公开源码解出 token。"
                       "请用私有渠道分发 token，或设置 IIA_BOOT_KEY 后自行保管密文。")

    """从 gitee 拉回加密配置，落成 `token_pool` 能直接读的镜像。

    **这是唯一需要被别处调用的函数。** 设计原则：
      - 本机已经有可用 token 时**不覆盖**（除非 force）——仓库里那份可能更旧，
        覆盖会把一颗还活着的换掉（`keystore.load()` 同一个理由）。
      - 任何失败都只是 `(False, 原因)`，绝不抛异常。
        调用方（`publish.credential` / 分析入口）据此决定要不要继续。
    """
    import keystore
    import token_pool

    if token_pool.candidates() and not force:
        return False, f"本机已有 {len(token_pool.candidates())} 颗 token，不覆盖（要强制加 force）"

    blob, why = get_blob(BLOCK_PATH)
    if blob is None:
        return False, why
    try:
        toks, raw_key = keystore.unpack(blob)
    except Exception as e:                                   # noqa: BLE001
        return False, (f"密文解不开：{e}；当前引导密钥来源：{keystore.boot_key()[1]}。"
                       f"若这份是用别的 IIA_BOOT_KEY 存的，把那个值设进环境变量再来")
    if not toks:
        return False, "密文里没有任何 token"
    p = keystore.write_shadow(toks)
    keystore._write_key(raw_key)                             # noqa: SLF001
    return True, f"已从 gitee 拉回 {len(toks)} 颗 → {p}（600），token_pool 直接可用"


def push_from_local() -> tuple[bool, str]:
    """把本机现有的 token 封箱加密后推到 gitee。"""
    import keystore
    import token_pool

    toks = [t for t in token_pool.candidates() if t]
    if not toks:
        return False, "本机没有任何 token，无从上传（先配一颗再推）"
    blob = keystore.pack(toks, keystore.load_key(create=True))

    tok, src = _token()
    if not tok:
        return False, f"没有引导凭证（{src}）"
    ok, why = _write(BLOCK_PATH, tok, blob,
                     f"vault: {len(toks)} tokens, {len(blob)} bytes")
    if not ok:
        return False, f"推失败 —— {why}"
    fps = ", ".join(t[:8] + "…" for t in toks)
    return True, f"已封箱推送 {len(toks)} 颗（{fps}）→ {VAULT_REPO}/{BLOCK_PATH}（{len(blob)} 字节）"


def set_switch(on: bool) -> tuple[bool, str]:
    """改行为开关（覆盖写）。"""
    tok, src = _token()
    if not tok:
        return False, f"没有引导凭证（{src}）"
    payload = json.dumps({"auto_rotate": on, "updated_at": _today()},
                         ensure_ascii=False).encode()
    ok, why = _write(SWITCH_PATH, tok, payload, f"switch auto_rotate={on}")
    if not ok:
        return False, f"写开关失败 —— {why}"
    return True, f"auto_rotate = {on}（已写入 {VAULT_REPO}/{SWITCH_PATH}）"


def _today() -> str:
    import datetime as dt
    return dt.date.today().isoformat()


def status() -> dict:
    """可安全打印的状态。**绝不包含任何 token 明文。**"""
    import keystore
    import token_pool

    tok, src = _token()
    out = {"guide_source": src, "guide_present": bool(tok),
           "vault": VAULT_REPO}
    if tok:
        code, _ = _api(SWITCH_PATH, tok)
        out["vault_reachable"] = f"HTTP {code}"
    sw = read_switch()
    out["auto_rotate"] = sw.get("auto_rotate")
    out["switch_source"] = sw.get("_source")
    out["switch_is_default"] = sw.get("_default")
    tp = token_pool.status()
    out["pool_total"] = tp["total"]
    out["pool_alive"] = tp["alive"]
    out["can_rotate"] = tp["can_rotate"]
    out["boot_key_source"] = keystore.boot_key()[1]
    return out


def main() -> int:
    args = sys.argv[1:]
    if "--status" in args or not args:
        s = status()
        print("gitee 开关台状态")
        for k, v in s.items():
            print(f"  {k:18} = {v}")
        if not s["can_rotate"]:
            # v76：删掉「池里不足 2 颗，再建一颗」这套说法。
            #   v75 已查证：理杏仁是**订阅制**，同一账号的多颗 token 共用一份订阅，
            #   到期会一起失效。所以「再建一颗」不是解法，是白跑一趟。
            #   这里能说的只有事实：现在几颗、以及「换」这个动作在当前形态下无意义。
            print("\n  ⚠️ can_rotate=False：池里只有 1 颗。"
                  "\n     注意——**这不是「再去建一颗」的理由**。理杏仁是订阅制，"
                  "\n     同一账号再建一颗会一起失效（v75 查证，官方条款原文）。"
                  "\n     真到失效那天，正确处理是去理杏仁**续费订阅**，不是加 token。")
        return 0
    if "--pull" in args:
        ok, msg = pull_into_shadow(force="--force" in args)
        print(("  ✅ " if ok else "  ⚠️ ") + msg)
        return 0 if ok else 1
    if "--push" in args:
        ok, msg = push_from_local()
        print(("  ✅ " if ok else "  ❌ ") + msg)
        return 0 if ok else 1
    if "--on" in args or "--off" in args:
        ok, msg = set_switch("--on" in args)
        print(("  ✅ " if ok else "  ❌ ") + msg)
        return 0 if ok else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
