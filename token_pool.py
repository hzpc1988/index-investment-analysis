#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""token 池与自动轮换（v52）。目标 B 的核心执行层。

## 先说清这个模块**不能**做什么

它不能让「任何时刻都有客观有效的 token」。凭据由理杏仁签发，
到期到换新之间的那段真空**不可消灭**，任何代码都变不出来。

## 它真正解决的是什么

用户的原话是「如果 token 失效，立即马上使用有效 TOKEN」。这句话隐含一个前提：
**手里不止一个 token**。所以真正要做三件事：

1. **多存几个**（池），不只一个
2. **发现失效就自动换**（本模块）
3. **换不到就降级出报告**（`data_source._degrade`，已有）

只要池里还有第二个能用，第 2 步就是「立即马上」——不需要人去后台点。

## 池里放什么

`~/.lixinger_tokens`，一行一个 token（`#` 开头为注释）。**明文，权限 600**。
为什么不加密：密钥要存在同一台机器上，加密只是把「偷一个文件」变成「偷两个文件」，
在单机场景下不增加实质安全性，却增加了「忘了密码就全废」的失败模式。
跨机器靠密码管理器搬运（见方案 §4.3 L1 的 C 方案），不靠本地加密。

## 轮换规则（为什么这样定）

- **一旦某个 token 返回 401，立刻标记失效并永久跳过**（本次进程内）。
  理杏仁的 401 是确定的（E11：失效与有效完全可区分），不存在「偶发 401」，
  所以不需要「失败 3 次才换」这种容错——那只会白白多扣两次配额。
- **失效标记要落盘**（`~/.lixinger_token_dead`），否则下个进程会先去撞同一颗死 token。
  落盘只记前 8 位指纹，不记完整 token。
- **全部失效时抛 `AllTokensDead`**，由上层决定降级还是报错——
  本模块不替调用方做这个决定。
"""
from __future__ import annotations

import os
import pathlib
import time

#: 主 token 文件（与 config.TOKEN_FILE_CANDIDATES 保持一致）
MAIN = pathlib.Path.home() / ".lixinger_token"
#: 池文件：一行一个
POOL = pathlib.Path.home() / ".lixinger_tokens"
#: 网盘落地的秘密（v67）。**只放本地、权限 600、绝不进仓库**。
#:
#: 为什么单开一个文件而不是直接并进 `~/.lixinger_tokens`：池是「人手工维护」的意图
#: （人往哪写、程序就从哪读），而秘密箱是「程序自己维护的镜像」。两者混在一个文件里，
#: 人删一次池就会把同步来的副本一起删掉，且看不出是谁删的。
SECRETS = pathlib.Path.home() / ".lixinger_secrets"
#: 失效记录：一行一个指纹
DEAD = pathlib.Path.home() / ".lixinger_token_dead"
#: 成功记录：`指纹 首次成功日 最近成功日`。用于反推实测寿命。
#:
#: ⚠️ 这个路径必须是**模块级变量**，不能在函数里现拼 `Path.home()/...`。
#: v52 第一版就是现拼的：`record_success` 于是绕过了测试对 `MAIN/POOL/DEAD`
#: 的重定向，把假 token（"NEWNEWNE"）真的写进了用户的家目录记录里。
#: 教训与 §4.3 L1 同源——**路径只要有一处在函数里硬编码，隔离就是假的**。
HIST = pathlib.Path.home() / ".lixinger_token_hist"


class AllTokensDead(RuntimeError):
    """池里所有 token 都失效了。这是**可达状态**，上层必须处理，不能假设不会发生。"""


def _read_lines(p: pathlib.Path) -> list[str]:
    if not p.is_file():
        return []
    out = []
    # utf-8-sig：兼容带 BOM 的 token 池/失效名单/历史文件（BOM 不得混进 token）。
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def _parse_token_file(p: pathlib.Path) -> list[str]:
    """解析 MAIN/POOL 的 token 文件，与 config._token_from_file 同源。

    低12：若文件含 `lixinger_tokens=...` / `lixinger_saved_at=...` 镜像键，则按
    逗号拆出镜像 token（忽略其它行/注释/空行）；否则按裸 token 文件逐行取
    非空非注释行。utf-8-sig 去 BOM。绝不把 `lixinger_tokens=A,B` 整行当 token。
    """
    if not p.is_file():
        return []
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return []
    lines = [line.strip() for line in raw.splitlines()
             if line.strip() and not line.lstrip().startswith("#")]
    mirror_seen = False
    mirror_tokens: list[str] = []
    for line in lines:
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        if key not in ("lixinger_tokens", "lixinger_saved_at"):
            continue
        mirror_seen = True
        if key == "lixinger_tokens":
            for tok in val.split(","):
                tok = tok.strip()
                if tok:
                    mirror_tokens.append(tok)
    if mirror_seen:
        return mirror_tokens
    return lines


def fingerprint(tok: str) -> str:
    """只取前 8 位。死 token 记录里不许出现完整串（§4.3 L5 的同一套纪律）。"""
    return tok[:8] if len(tok) >= 8 else tok


def dead_set() -> set[str]:
    return set(_read_lines(DEAD))


def mark_dead(tok: str) -> None:
    fp = fingerprint(tok)
    # v75：记一条探活失败。即便这颗之前已在名单里也照记——
    #   「连续失败天数」靠的就是每次都落一条，早退就会断档。
    try:
        import subscription_probe
        subscription_probe.record(False, fp, "401")
    except Exception:                                        # noqa: BLE001
        pass
    already = dead_set()
    if fp in already:
        return
    DEAD.parent.mkdir(parents=True, exist_ok=True)
    with DEAD.open("a", encoding="utf-8") as f:
        f.write(f"{fp}\n")
    try:
        os.chmod(DEAD, 0o600)
    except OSError:
        pass


def revoke_dead(tok: str) -> None:
    """用户换上新 token 后，可能需要把某个指纹从死亡名单里移除（比如误判）。"""
    fp = fingerprint(tok)
    if not DEAD.is_file():
        return
    keep = [x for x in _read_lines(DEAD) if x != fp]
    try:
        DEAD.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    except OSError:
        pass


def _age_days(p: pathlib.Path) -> int | None:
    """文件最后一次写入距今多少天。拿不到返回 None（**不猜**）。"""
    try:
        return int((time.time() - p.stat().st_mtime) // 86400)
    except OSError:
        return None


def shadow_tokens() -> list[str]:
    """读网盘镜像（`SECRETS` 里的 `lixinger_tokens` 段）。

    为什么要有这一层：v52 的全部机制都假设「这台机器上已经有一颗 token」。
    换终端/换对话窗口/换沙箱时这个假设不成立，于是每次都要人重新粘一遍——
    用户的原话是「跨终端跨平台跨窗口 Token 失效时更换有效 TOKEN」，
    而 v52–v66 只做到了「有第二颗时自动换」，**没做到「没 token 时自己弄到一颗」**。

    这一段只负责「读」，写入由 `keystore.py` 完成（那里要处理解密与权限）。
    格式极简，一行一条 `KEY=VALUE`，`#` 开头为注释：

        lixinger_tokens=T1,T2
        lixinger_saved_at=2026-10-21

    ⚠️ 为什么用逗号而非换行：这个文件将来可能被整体塞进一个环境变量或 JSON，
    换行会让「一行一条」的解析在两种容器里表现不同，而那种差异不会报错，只会少读几颗。
    """
    if not SECRETS.is_file():
        return []
    out: list[str] = []
    for ln in _read_lines(SECRETS):
        if "=" not in ln:
            continue
        k, _, v = ln.partition("=")
        if k.strip() != "lixinger_tokens":
            continue
        for t in v.split(","):
            t = t.strip()
            if t and t not in out:
                out.append(t)
    return out


def shadow_age_days() -> int | None:
    return _age_days(SECRETS)


def candidates() -> list[str]:
    """按优先级返回**去重后的候选列表**：环境变量 > 主文件 > 池 > 网盘镜像。

    去重很重要：主文件通常也是池里的第一行，不去重会让同一个死 token 被撞两次。
    """
    seen: set[str] = set()
    out: list[str] = []

    def add(t: str | None) -> None:
        if not t:
            return
        t = t.strip()
        if not t or t in seen:
            return
        seen.add(t)
        out.append(t)

    add(os.environ.get("LIXINGER_TOKEN"))
    # M-11：MAIN 与 config._token_from_file 同源——逐行跳过空行/注释（utf-8-sig），
    # 第一颗是 config.read_token() 的值；后续行也加入候选池供 rotate 使用，
    # 不再把整份多行文件 `.strip()` 成一颗畸形 token。
    for t in _parse_token_file(MAIN):
        add(t)
    for t in _parse_token_file(POOL):
        add(t)
    # v67：网盘镜像放最后。它和池里那一份通常是同一颗（会被去重），
    # 真正起作用的是「池空了 / 换了新机器」那种处境——那时前面全空，只剩它。
    for t in shadow_tokens():
        add(t)

    # 已知失效的排到最后（而不是直接丢掉）。
    # 为什么不丢：死亡名单可能是误判（比如服务端短暂异常被记成 401），
    # 全部试完之前不能排除任何一个。
    dead = dead_set()
    alive = [t for t in out if fingerprint(t) not in dead]
    zombie = [t for t in out if fingerprint(t) in dead]
    return alive + zombie


def rotate(current: str) -> str:
    """拿到「下一个与 current 不同、且**不在死亡名单里**」的候选。

    ⚠️ v67 修一个真错：以前这里是 `if t != current: return t`，
    而 `candidates()` 把死 token **排在最后而不是丢掉**（故意的，防误判）。
    两者一凑，`rotate` 会在「只有一颗活 + 一颗死」时把**那颗死的**换上来，
    再 401、再换回原来那颗，来回打转直到 `MAX_TOKEN_ROTATIONS` 用尽。
    用户在日志里看到的是「已换到 XXX」，然后仍然是 401——
    **换过了 ≠ 换成了**，而旧代码没有区分这两件事。

    为什么 `candidates()` 仍然保留死 token：探测脚本 `token_probe.py`
    要对每一颗各发一次真实请求，它需要看到死的那颗才能「复活」误判。
    所以「丢掉死的」这件事只该发生在 `rotate` 这一步，不该发生在取候选那一步。
    """
    c = candidates()
    if not c:
        raise AllTokensDead(
            "token 池是空的 —— 既没有本地 token，也没有网盘镜像。\n"
            f"  1. 把 token 写进 {POOL}（一行一个）\n"
            "  2. 或者跑一次 `python3 keystore.py --save` 把现有 token 加密保存；换机器恢复时"
            "必须另外提供同一引导密钥（IIA_BOOT_KEY 或 ~/.lixinger_boot），v78 起密文不自带钥匙\n"
            "  取 token：https://www.lixinger.com/open/api"
        )
    dead = dead_set()
    fresh = [t for t in c if t != current and fingerprint(t) not in dead]
    for t in fresh:
        return t
    # 区分两种「换不了」：别的颗全死了 vs 本来就只有一颗。要做的事完全不同。
    others = [t for t in c if t != current]
    if others:
        raise AllTokensDead(
            f"除当前这颗外还有 {len(others)} 颗，但都已在失效名单里"
            f"（{', '.join(fingerprint(t) + '…' for t in others)}）。\n"
            f"  多颗同时失效，通常不是某颗烂了，而是**同一份订阅到期**——"
            f"去 https://www.lixinger.com/open/api 看订阅状态。\n"
            f"  若确认是单颗被重置，再单独换那一颗（池文件 {POOL}）。"
        )
    # v75：只有一颗时的旧文案说「池子太小，请再建一个」——**方向错了**。
    #   理杏仁官方条款（open/api/precaution）：购买后在有效期内**不限次**使用；
    #   开放平台订阅独立于普通会员。所以失效原因不是「次数用完」，而是**订阅到期**。
    #   而同一账号的多颗 token 共用一份订阅，**再建一颗会一起失效**。
    #   按旧文案去做，用户会白建一个，然后发现还是不行。
    raise AllTokensDead(
        f"唯一的 token（{fingerprint(current)}…）返回了 401。\n"
        f"  这**不是**要你再建一颗——同一账号的 token 共用一份订阅，建了会一起失效。\n"
        f"  按可能性排序：\n"
        f"  ① 订阅到期了：去 https://www.lixinger.com/open/api 续费\n"
        f"  ② token 被重置过：在那个页面上重新复制一次，覆盖 {POOL}\n"
        f"  ③ 网络/服务端抖动：跑 `python3 probe_subscription.py` 确认一次再说\n"
        f"  （本机探活历史：见 ~/.lixinger_probe.jsonl）"
    )


def status() -> dict:
    """可安全打印的状态（不含 token 本体）。"""
    c = candidates()
    dead = dead_set()
    return {
        "total": len(c),
        "alive": sum(1 for t in c if fingerprint(t) not in dead),
        "dead": sum(1 for t in c if fingerprint(t) in dead),
        "pool_file": str(POOL),
        "pool_exists": POOL.is_file(),
        "main_exists": MAIN.is_file(),
        # 能不能实现「失效立即换」，只看这一条：alive >= 2
        "can_rotate": sum(1 for t in c if fingerprint(t) not in dead) >= 2,
    }


def record_success(tok: str) -> None:
    """记一次成功。用于反推 token 寿命：首次成功日 / 最近成功日。"""
    p = HIST
    fp = fingerprint(tok)
    today = time.strftime("%Y-%m-%d")
    lines = _read_lines(p)
    found = False
    for i, ln in enumerate(lines):
        parts = ln.split()
        if parts and parts[0] == fp:
            first = parts[1] if len(parts) > 1 else today
            lines[i] = f"{fp} {first} {today}"
            found = True
            break
    if not found:
        lines.append(f"{fp} {today} {today}")
    # v90：家目录可能只读（DSH 沙箱 / 容器）。写不进历史只说明「没法记录寿命」，
    # 不能把 E1 判成「token 不可用」——实测 PermissionError 就是这么冒到预检的。
    try:
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass
    except OSError:
        pass

    # v75：顺手记一条探活成功。这样「订阅哪天开始断了」不用额外跑脚本，
    #   正常使用过程中就自动积累了证据。失败不能影响主流程（记录是副产物）。
    try:
        import subscription_probe
        subscription_probe.record(True, fp, "取数成功")
    except Exception:                                        # noqa: BLE001
        pass


def lifetimes() -> list[dict]:
    """每颗 token 的实测寿命（首次成功 → 最近成功 / 或死亡日）。"""
    hist = {}
    for ln in _read_lines(HIST):
        parts = ln.split()
        if len(parts) >= 3:
            hist[parts[0]] = (parts[1], parts[2])
    dead = dead_set()
    out = []
    for fp, (first, last) in hist.items():
        out.append({
            "fp": fp, "first_ok": first, "last_ok": last,
            "dead": fp in dead,
            # 天数只是「已知至少活了这么久」，不是「寿命上限」
            "known_days": _days(first, last),
        })
    return out


def _days(a: str, b: str) -> int | None:
    try:
        ta = time.mktime(time.strptime(a, "%Y-%m-%d"))
        tb = time.mktime(time.strptime(b, "%Y-%m-%d"))
        return int((tb - ta) // 86400)
    except (ValueError, OverflowError):
        return None
