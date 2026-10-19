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
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def fingerprint(tok: str) -> str:
    """只取前 8 位。死 token 记录里不许出现完整串（§4.3 L5 的同一套纪律）。"""
    return tok[:8] if len(tok) >= 8 else tok


def dead_set() -> set[str]:
    return set(_read_lines(DEAD))


def mark_dead(tok: str) -> None:
    fp = fingerprint(tok)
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
    DEAD.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")


def candidates() -> list[str]:
    """按优先级返回**去重后的候选列表**：环境变量 > 主文件 > 池。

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
    add(MAIN.read_text(encoding="utf-8").strip() if MAIN.is_file() else None)
    for t in _read_lines(POOL):
        add(t)

    # 已知失效的排到最后（而不是直接丢掉）。
    # 为什么不丢：死亡名单可能是误判（比如服务端短暂异常被记成 401），
    # 全部试完之前不能排除任何一个。
    dead = dead_set()
    alive = [t for t in out if fingerprint(t) not in dead]
    zombie = [t for t in out if fingerprint(t) in dead]
    return alive + zombie


def rotate(current: str) -> str:
    """拿到「下一个与 current 不同」的候选。没有就抛 AllTokensDead。"""
    c = candidates()
    if not c:
        raise AllTokensDead(
            "token 池是空的。至少要有两个 token 才谈得上「失效立即换」：\n"
            f"  1. 把主 token 写进 {MAIN}\n"
            f"  2. 去理杏仁后台再建一个，追加到 {POOL}（一行一个）"
        )
    for t in c:
        if t != current:
            return t
    raise AllTokensDead(
        f"池里只有 1 个 token（{fingerprint(current)}…），它失效后没有可换的。\n"
        f"这不是代码问题，是**池子太小**：请再建一个写入 {POOL}"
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
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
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
