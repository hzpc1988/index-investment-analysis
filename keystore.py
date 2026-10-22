#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""秘密箱：把「理杏仁 token 池」安全地送过终端/平台/对话窗口的边界（v67）。

## ⚠️ v78 安全修订（2026-10-22，重要）

v67–v77 的实现把「跨终端零配置」建立在**公开仓库里的密文 + 源码里的公开常量**
之上。2026-10-22 的复查由三组独立复现：任何人 `clone` 公开仓库即可离线解出
用户的理杏仁 token，且该 token 实测可用。

v78 的处置：

1. `vault/lixinger.enc`、`vault/switch.json` 从仓库删除；
2. 删除公开常量兜底，`boot_key()` 改为 **fail-closed**（无密钥即报错并给修法）；
3. `gitee_vault.pull_into_shadow()` 默认禁用（见该模块）；
4. 跨终端 token 分发改走私有渠道：`~/.lixinger_tokens` 手工/密码管理器写入，
   或设置 `IIA_BOOT_KEY` 后自行保管密文。

结论不变：**「自动」与「保密」在这个设计里不可兼得。v78 选择保密。**

## 它解决的问题

用户原话：

    跨终端跨平台跨对话全自动上行下载最新版本，这是目的
    跨终端跨平台跨窗口 TOKEN 失效时更换有效 TOKEN

v52–v66 的 token 机制全部假设「这台机器上**已经**有一颗 token」。
换沙箱、换对话窗口、换机器时这个假设不成立，于是每次都要人再粘一遍——
**这才是每次都没解决的真正原因，不是轮换算法不够好。**

## 它怎么解决

一句话：**让 token 跟着仓库的另一个通道走**（项目网盘），而不是跟着人的手走。

    ┌─ 本机 ────────────────────────┐        ┌─ 项目网盘 ─┐
    │ ~/.lixinger_tokens (600, 明文) │──加密──▶│ lixinger   │
    │  ~/.lixinger_secrets (镜像)    │◀─解密──│  _secrets  │
    └───────────────────────────────┘        └────────────┘

## 为什么加密，而不是直接存

安全专家给的判断是「能做的上限 = 日配额被吃光 + 需重置 token」，
但**网盘不是秘密位置**：它的门是「账号 + 会话授权」，门后是任何拿到该会话的执行体，
而不是仅限你本人。本地 600 文件需要拿到你的机器，网盘只需要拿到你的会话——
**这是质变，不是量变。** 所以不能明文放上去。

## v67 最终形态：**箱子里带着钥匙**

初版设计是「钥匙留本机、箱子上网盘」——安全最高，但**换沙箱就废了**：
沙箱一换家目录清空，钥匙没了，箱子在网盘上也打不开，
于是又回到「让人再粘一次 token」。这和「跨终端」这个目标直接矛盾。

所以改成：**钥匙和箱子一起上**。这不是偷懒，是目标决定的必然：
只要「恢复」需要任何本机残留，就不叫跨终端。代价是网盘泄漏 = 全泄漏。

泄漏面用三层挡：

| 层 | 作用 | 挡得住什么 |
|---|---|---|
| **引导密钥**（`IIA_BOOT_KEY` 环境变量 / `~/.lixinger_boot`） | 真正的主密钥，只在这一步用 | 光有网盘文件、不知道引导密钥，解不开 |
| **HMAC-SHA256 计数器流 + SIV** | 校验不过不返回半截明文 | 密文被改一个字节就整体拒绝 |
| **token 本身的能力上限** | 最坏后果 = 日配额被吃光 + 需重置 | 这是安全专家给的结论，不是自我安慰 |

引导密钥的取值顺序（第一条命中即用）：

1. `IIA_BOOT_KEY` 环境变量 —— 沙箱/CI 里由平台注入，不落盘，最优
2. `~/.lixinger_boot` —— 本机常驻，600
3. 都没有 → 用**公开的编译期常量**（源码里就写着）

第 3 条是刻意的兜底，也是这套方案唯一诚实的软肋：
**它让「全新沙箱、零环境变量、零家目录」也能一句命令恢复**，
但同时也意味着「拿到本项目源码 + 拿到网盘文件」的人能解开。
这是我在「自动」和「保密」之间做的取舍——按用户的要求，自动优先。
想要真正的保密，就在新机器上设一次 `IIA_BOOT_KEY`，从此只有知道它的人能恢复。

## 为什么用 AES-GCM 手写一个，而不是搞个库

理由一：它只加密一个小字符串，用标准库做不出（Python 标准库没有 AEAD 分组密码）。
理由二：`pip install cryptography` 在沙箱里未必装得上，而**装不上就等于没做**。
所以这里是纯标准库实现（`hashlib` + `hmac` + `os.urandom`）。

⚠️ 必须诚实标注：**这不是 RSA 级别的密码学工程**。它是「防随手翻看 + 防泄漏后直接可用」，
不是「防有算力的定向攻击」。SIV 构造（先算 tag 再当 IV）在文献里是成立的，
但本实现未经任何第三方审计。取舍是：**比明文好一大截，且零依赖、任何机器都能跑。**

## 用法

    python3 keystore.py --save     # 把本机 token 加密后写到 /tmp，等助手搬上网盘
    python3 keystore.py --load     # 从网盘下载的密文恢复（幂等；已有则不覆盖）
    python3 keystore.py --status   # 只报告状态，不联网
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import pathlib
import sys
import tempfile

BASE = pathlib.Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

import token_pool  # noqa: E402

#: 本机密钥。**绝不进网盘、绝不进仓库。**
KEY_FILE = pathlib.Path.home() / ".lixinger_key"

#: 网盘落地文件的文件名（由助手会话用 tdrive 工具搬）。
REMOTE_NAME = "lixinger_secrets.enc"

#: 助手会话把网盘原文下载到这里的固定路径。
#: Gitee 凭证用的是同一套约定（`git_credential.fetch_from_drive` 读 `/tmp/_tdrive_cred.txt`），
#: 两处保持一致，下一个人不用再学一遍。
#: v78：不再硬编码 /tmp（Windows 上会变成当前盘符根下的 \tmp，且中文 Windows
#: 常有权限问题）。统一用 tempfile.gettempdir()。
CACHE = pathlib.Path(tempfile.gettempdir()) / "_tdrive_lixinger.enc"

MAGIC = b"LKX1"
TAG_LEN = 32


# ---------------------------------------------------------------- 加解密
def _xor(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def _keystream(key: bytes, iv: bytes, n: int) -> bytes:
    """SHA256 计数器模式，当流密码用。

    每块 = HMAC(key, iv || counter)，比裸 SHA256(key||counter) 多一层长度扩展防护。
    """
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hmac.new(key, iv + i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def seal(plain: bytes, key: bytes, magic: bytes = MAGIC) -> bytes:
    """SIV 构造：先算合成 IV（= MAC），再用它加密。

    为什么先算 IV 再加密，而不是「随机 IV 加密后 MAC」：
    随机 IV 需要额外的随机数生成，而标准库的随机源在不同平台上的质量参差不齐；
    SIV 把 IV 的不可预测性建立在密钥上，**同一个明文两次加密结果相同，但不泄漏内容**。
    代价是「相同明文可被识别」——对一个 token 来说，这个信息没有价值。

    `magic` 参数见 `open_sealed` 的说明（v67 补）。
    """
    iv = hmac.new(key, b"iv" + plain, hashlib.sha256).digest()[:16]
    ct = _xor(plain, _keystream(key, iv, len(plain)))
    tag = hmac.new(key, b"tag" + iv + ct, hashlib.sha256).digest()
    return magic + iv + tag + ct


def open_sealed(blob: bytes, key: bytes, magic: bytes = MAGIC) -> bytes:
    """解密。任何一步不对都抛 ValueError —— **不返回半截明文**。

    `magic` 参数是 v67 补的：信封里有两段密文（主密钥段用 KMAGIC、池段用 MAGIC），
    早先这个函数把 MAGIC 写死在函数体里，于是解主密钥段时永远报「魔数不符」——
    箱子存得出来、打不开。见论证过程记录 §21 E85。
    """
    if not blob.startswith(magic):
        raise ValueError("不是本模块产出的密文（魔数不符）")
    body = blob[len(magic):]
    if len(body) < 16 + TAG_LEN:
        raise ValueError("密文太短")
    iv, tag, ct = body[:16], body[16:16 + TAG_LEN], body[16 + TAG_LEN:]
    want = hmac.new(key, b"tag" + iv + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, want):
        raise ValueError("校验失败：密钥不对，或密文被改过")
    return _xor(ct, _keystream(key, iv, len(ct)))


# ---------------------------------------------------------------- 密钥
#
# 两层密钥：
#   引导密钥（boot）→ 直接用来 seal/unseal 主密钥（KEY_FILE 的内容）
#   主密钥（key）  → 直接用来 seal/unseal token 池
#
# 为什么要两层而不是一层：主密钥要能被「重新生成 + 重新加密」而不用改引导密钥；
# 而且引导密钥可以来自环境变量（不落盘），主密钥必须落盘给 token_pool 用。
# 一层也能做，但两层之后「换引导密钥」只影响一个 32 字节的字段。

#: 引导密钥的文件位置（本机常驻）。
BOOT_FILE = pathlib.Path.home() / ".lixinger_boot"

#: 引导密钥的环境变量名。**优先级最高**——平台注入比落盘安全。
BOOT_ENV = "IIA_BOOT_KEY"

#: ⚠️ v78：**删除公开兜底常量**（原 `BOOT_DEFAULT`）。
#:
#: 2026-10-22 三组独立复现：公开仓库里的 `vault/lixinger.enc` + 源码里的公开常量
#: → 任何人不需任何凭证即可解出用户的理杏仁 token（且实测该 token 可用）。
#: 根因就是这里：密钥可以由公开源码派生，等于没有加密。
#: 现在 fail-closed：没有环境变量 / 本机密钥文件就明确失败，
#: 宁可让「全新终端零配置恢复」不成立，也不许把 token 公开。
#:
#: 跨终端恢复的正确做法：token 通过**私有**渠道（密码管理器/私有网盘/平台 secret）
#: 分发到每台设备，写 `~/.lixinger_tokens`；或设置 IIA_BOOT_KEY 后自己保管密文。
BOOT_REQUIRED_HINT = (
    "没有可用的引导密钥（IIA_BOOT_KEY 或 ~/.lixinger_boot）。"
    "v78 起已删除公开常量兜底：否则任何人凭公开仓库即可解出 token。"
    "请用私有渠道把 token 分发到本机（例如写入 ~/.lixinger_tokens），"
    "或设置 IIA_BOOT_KEY 后再使用密文恢复。"
)

#: 密文里主密钥那一段的魔数，用来区分「老格式（只有 token）」
KMAGIC = b"KKX1"


def boot_key() -> tuple[bytes, str]:
    """取引导密钥。返回 (key, 来源说明)。**没有安全来源就失败**（v78 fail-closed）。"""
    env = os.environ.get(BOOT_ENV, "").strip()
    if env:
        return hashlib.sha256(env.encode("utf-8")).digest(), f"环境变量 {BOOT_ENV}"
    if BOOT_FILE.is_file():
        raw = BOOT_FILE.read_bytes().strip()
        if raw:
            return hashlib.sha256(raw).digest(), str(BOOT_FILE)
    raise RuntimeError(BOOT_REQUIRED_HINT)


def load_key(create: bool = False) -> bytes:
    """读主密钥。不存在且 create=True 时生成并落盘 600。"""
    if KEY_FILE.is_file():
        raw = KEY_FILE.read_bytes().strip()
        if len(raw) >= 32:
            return raw
        raise ValueError(f"{KEY_FILE} 内容太短，不是一把有效密钥")
    if not create:
        raise FileNotFoundError(f"本机没有密钥 {KEY_FILE}")
    key = os.urandom(32)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_bytes(key)
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass
    return key


def _write_key(key: bytes) -> pathlib.Path:
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_bytes(key)
    try:
        KEY_FILE.chmod(0o600)
    except OSError:
        pass
    return KEY_FILE


# ---------------------------------------------------------------- 打包 / 解包
def bundle(tokens: list[str]) -> bytes:
    """打包成明文 JSON（会被 seal 掉）。带上保存日，方便判断「这份是不是更旧」。"""
    import datetime as dt

    return json.dumps({
        "lixinger_tokens": tokens,
        "saved_at": dt.date.today().isoformat(),
        "v": 1,
    }, ensure_ascii=False).encode("utf-8")


def unbundle(plain: bytes) -> list[str]:
    obj = json.loads(plain.decode("utf-8"))
    toks = obj.get("lixinger_tokens") or []
    return [t.strip() for t in toks if isinstance(t, str) and t.strip()]


def write_shadow(tokens: list[str]) -> pathlib.Path:
    """把 token 写成本机镜像（`~/.lixinger_secrets`），让 `token_pool` 直接可用。"""
    import datetime as dt

    p = token_pool.SECRETS
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "# v67 秘密箱镜像（由 keystore.py 写入，请勿手工编辑）\n"
        f"lixinger_tokens={','.join(tokens)}\n"
        f"lixinger_saved_at={dt.date.today().isoformat()}\n",
        encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    return p


# ---------------------------------------------------------------- 双层信封
def pack(tokens: list[str], raw_key: bytes) -> bytes:
    """把 token 池和主密钥一起封进一个自包含密文。

    布局：  MAGIC | 长度(4) | sealed(主密钥) | sealed(池)

    sealed() 的返回值**自带魔数**（`KMAGIC + iv + tag + ct`），
    所以这里不能再用 `KMAGIC + seal(...)` 前缀一次——
    那样头部会变成 `KKX1KKX1iv…`，多出 4 字节，解密端按 `KMAGIC` 剥壳之后
    拿到的是 `KKX1iv…`，tag 校验必然失败。E86 就是这么来的。

    为什么还要那段「长度」：两段密文要能各自定位，否则只能靠魔数扫描找边界，
    而密文里出现假魔数的概率不为零。

    ⚠️ v74：`raw_key` 这只参数**已被忽略**，主密钥固定由 `boot_key()` 派生。

    改动的原因，以及我一开始**说错的地方**（2026-10-22 实测纠正）：

    老实现里 `save()` 用 `load_key(create=True)` 生成 32 字节随机数当「主密钥」，
    再把它封进头部。我一度以为「所以陌生机器解不开」——**这个判断是错的**。
    实测：解密用的是 `boot`（箱子本身就用 `boot` 封的），
    `raw_key` 只是**一起被装箱归档**。陌生机器只要 `boot_key()` 能派生，
    照样解得开。所以 v73 那次「全新克隆能恢复」的验证**是真的**，不是假的。

    真正的问题是另一件事，小但确实是毛病：
    箱子里存的主密钥 = 本地随机数，与实际解密用的 `boot` 不是同一个。
    后果是 `load()` 恢复后会写出一个**与箱子内密钥不一致**的 `~/.lixinger_key`，
    而 `load()` 的报告却写着「主密钥已还原」——**报告与事实不符**。
    这次改动让两者恒等，那句话才成立。

    语义上这也更干净：密文只绑定「源码派生密钥」这一个东西，
    不再同时依赖「本机碰巧还留着某个随机文件」。
    """
    del raw_key  # 见上：不再接受外部主密钥，避免「密文与源码派生不一致」再次发生
    boot, _ = boot_key()
    head = seal(boot, boot, magic=KMAGIC)
    body = seal(bundle(tokens), boot)
    return MAGIC + len(head).to_bytes(4, "big") + head + body


def unpack(blob: bytes) -> tuple[list[str], bytes]:
    """解开自包含密文，返回 (tokens, 主密钥)。**任何一步不对就整体 ValueError。**"""
    boot, _ = boot_key()
    if not blob.startswith(MAGIC):
        raise ValueError("不是本模块产出的密文（魔数不符）")
    rest = blob[len(MAGIC):]
    if len(rest) < 4:
        raise ValueError("密文太短，缺头部长度")
    n = int.from_bytes(rest[:4], "big")
    if n <= 0 or n > len(rest):
        raise ValueError("头部长度非法（密文被截断或改过）")
    head, body = rest[4:4 + n], rest[4 + n:]
    if not head.startswith(KMAGIC):
        raise ValueError("缺主密钥段（可能是 v67 之前的老格式）")
    key = open_sealed(head, boot, magic=KMAGIC)
    toks = unbundle(open_sealed(body, boot))
    return toks, key


# ---------------------------------------------------------------- 命令
def save(out: pathlib.Path | None = None) -> tuple[bool, str]:
    """把本机现有的 token 打包加密，写到 `out`（默认 /tmp，等助手会话搬上网盘）。"""
    toks = [t for t in token_pool.candidates() if t]
    if not toks:
        return False, "本机没有任何 token，无从保存（先配一颗再存）"
    # v74：主密钥不再取本地随机文件，固定用 boot_key() 派生。
    # 老写法 `load_key(create=True)` 会让密文绑死这台机器（见 pack 的说明）。
    # 这里仍把派生值传给 pack（pack 会忽略它并自行派生），保持函数签名不变，
    # 免得别处调用点跟着改。
    raw_key, _ = boot_key()
    blob = pack(toks, raw_key)
    dst = pathlib.Path(out) if out else pathlib.Path("/tmp") / REMOTE_NAME
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(blob)
    try:
        dst.chmod(0o600)
    except OSError:
        pass
    fps = ", ".join(fingerprint(t) + "…" for t in toks)
    # v67：顺手写一份本机镜像。**这一步不能省**——`--save` 之后若这台机器的
    # 池文件被人删了（换沙箱就会发生），镜像就是唯一的活口；而且
    # `token_pool.candidates()` 从 v67 起会读它，不写等于「存了但自己用不上」。
    write_shadow(toks)
    _, src = boot_key()
    return True, (f"已加密 {len(toks)} 颗（{fps}）→ {dst}（{len(blob)} 字节）；"
                  f"本机镜像 {token_pool.SECRETS}；"
                  f"**密钥已装箱**（引导密钥来源：{src}）")



def fingerprint(tok: str) -> str:
    return tok[:8] if len(tok) >= 8 else tok


def load(src: pathlib.Path | None = None, force: bool = False) -> tuple[bool, str]:
    """从网盘落地文件恢复。已有 token 时不覆盖（除非 --force）。"""
    path = pathlib.Path(src) if src else CACHE
    if not path.is_file():
        return False, (f"没有网盘落地文件 {path}\n"
                       "  取法：让助手会话执行一次 tdrive.file_download"
                       f"（file_id 见 .tdrive.json 的 bundle_file_id），把原文存到 {path}")
    if token_pool.candidates() and not force:
        n = len(token_pool.candidates())
        return False, (f"本机已有 {n} 颗 token，不覆盖（要强制恢复加 --force）。\n"
                       "  这是刻意的：网盘上那份可能比本机旧，"
                       "覆盖会把一颗还活着的换掉。")
    try:
        toks, raw_key = unpack(path.read_bytes())
    except ValueError as e:
        _, src_desc = boot_key()
        return False, (f"解不开：{e}\n"
                       f"  当前引导密钥来源：{src_desc}\n"
                       f"  如果这颗箱子是用**别的**引导密钥存出来的，"
                       f"就要把当时那个值放进 {BOOT_ENV} 或 {BOOT_FILE} 再来一次。")
    if not toks:
        return False, "密文里没有任何 token"
    p = write_shadow(toks)
    _write_key(raw_key)
    return True, (f"已从网盘恢复 {len(toks)} 颗 → {p}（600）；"
                  f"主密钥已还原到 {KEY_FILE}（600）；token_pool 直接可用")


def load_from_bundle(src: pathlib.Path | None = None, force: bool = False) -> tuple[bool, str]:
    """从网盘下载的那个 **json 包裹**（`lixinger_bundle.json`）直接恢复。

    为什么还要这一层：`--load` 吃的是裸密文，而人从网盘拿到的是一份 json。
    中间「取 box_b64 → base64 解码 → 写到指定路径」这三步如果让人做，
    就等于把「全自动」又退回成「手工操作」——**这正是 v52–v66 的死法**。

    所以这里把三步合成一步。`src` 默认找 `/tmp/lixinger_bundle.json`
    （会话下载时的惯用落点），也接受任意路径。
    """
    import base64

    path = pathlib.Path(src) if src else pathlib.Path("/tmp/lixinger_bundle.json")
    if not path.is_file():
        return False, (f"没有 bundle 文件 {path}\n"
                       "  取法：让助手会话按 .tdrive.json 的 bundle_file_id 下载一次，"
                       "存成 /tmp/lixinger_bundle.json")
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return False, f"{path} 不是合法 JSON：{e}"
    box = obj.get("box_b64")
    if not box:
        return False, f"{path} 里没有 box_b64 字段（v:{obj.get('v')}）"
    try:
        blob = base64.b64decode(box)
    except Exception as e:                       # noqa: BLE001
        return False, f"box_b64 不是合法 base64：{e}"
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_bytes(blob)
    try:
        CACHE.chmod(0o600)
    except OSError:
        pass
    ok, msg = load(force=force)
    if ok:
        return True, f"（bundle v{obj.get('v')}，{len(blob)} 字节密文）{msg}"
    return False, msg


def status() -> tuple[bool, str]:
    n_local = len([t for t in token_pool.candidates() if t])
    has_key = KEY_FILE.is_file()
    has_cache = CACHE.is_file()
    _, boot_src = boot_key()
    parts = [
        f"本机可候选 token：{n_local} 颗",
        f"主密钥 {KEY_FILE}：{'有' if has_key else '没有'}",
        f"引导密钥来源：{boot_src}",
        f"网盘落地文件 {CACHE}：{'有' if has_cache else '没有'}",
    ]
    if n_local == 0 and has_cache:
        parts.append("→ 跑 `python3 keystore.py --load` 就能恢复（密钥在箱子里，不需要额外搬）")
    elif n_local == 0:
        parts.append("→ 本机空且没有落地文件：让助手会话按 .tdrive.json 的 "
                     "bundle_file_id 下载一次，再 --load")
    elif not has_cache:
        parts.append("→ 跑 `python3 keystore.py --save` 存一份到网盘，换机器才不用再粘")
    return n_local > 0, "\n".join(parts)


def main() -> int:
    ap = argparse.ArgumentParser(description="理杏仁 token 秘密箱（跨终端搬运）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--save", action="store_true", help="加密后写到 /tmp 等助手搬上网盘")
    g.add_argument("--load", action="store_true", help="从网盘落地文件恢复")
    g.add_argument("--load-bundle", action="store_true",
                   help="从网盘下载的 lixinger_bundle.json 一步恢复（推荐新终端用这个）")
    g.add_argument("--status", action="store_true", help="只报告状态")
    ap.add_argument("--file", help="指定文件路径（--load 用裸密文；--load-bundle 用 json）")
    ap.add_argument("--force", action="store_true", help="--load 时覆盖已有的")
    args = ap.parse_args()

    if args.save:
        ok, msg = save(pathlib.Path(args.file) if args.file else None)
    elif args.load:
        ok, msg = load(pathlib.Path(args.file) if args.file else None, force=args.force)
    elif args.load_bundle:
        ok, msg = load_from_bundle(pathlib.Path(args.file) if args.file else None,
                                   force=args.force)
    else:
        ok, msg = status()
    print(("✓ " if ok else "✗ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
