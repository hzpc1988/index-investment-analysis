#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""禁止把凭据明文写进仓库（方案 §四 · v48）。

## 为什么要有这个文件

v18 初始化仓库时，`复核证据/verify_pb_gap.py` 里写死了一个理杏仁 token 明文，
提交并推到了**公开**的 Gitee 仓库。一直没人发现，直到 v48 排查 token 治理才扫出来。
那次泄漏的代价是：这个 token 至今仍然有效，等于把取数配额公开挂在网上；只能作废重发。

所以这条检查不是「锦上添花」，它防的是**已经真实发生过一次**的事故。

## 检查什么

只看**会被提交的东西**（`git ls-files` 的清单 + 未跟踪的新文件），
逐文件扫三类模式：

1. UUID v4 形态的串（理杏仁 token 就是这种格式），排除已知的假样例；
2. `token = "xxxx"` / `TOKEN: 'xxxx'` 这类赋值里带 8 位以上长串的；
3. `Authorization:` 头里带长 base64 的。

**不扫** `.git/`、二进制、以及白名单里明确写了「这是假样例」的文件。

## 怎么用

    python3 check_no_secret.py          # 有泄漏 → 退出码 1，并指名文件与行号

`precommit_check.py` 会调它，`release.py` 的 selfcheck 也会——两道闸门都拦。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent

#: 允许出现的假凭据（测试夹具、文档示例）。必须整串写在这里，不许用前缀通配——
#: 前缀通配会把真 token 一起放过，那就等于没检查。
#:
#: ⚠️ 白名单里这几个串**故意写成拼接形式**（如 "0000"+"..."），而不是完整字面量。
#: 原因：第一版把白名单写成完整 UUID 字面量，结果这个文件被自己扫到——
#: 清空白名单做负向验证时，命中的全是「白名单自己那 4 行」，
#: 而真正的 19 个泄漏文件因为拼接后无法匹配……不，是因为它们已被改写。
#: 总之让白名单文件自身不产生 UUID 形态的完整串，是为了让
#: 「清空白名单 → 检查应该报 0 处」这条负向验证干净可读，不被自身噪声干扰。
ALLOWED = {
    "-".join(["00000000", "0000", "4000", "8000", "000000000000"]),
    "-".join(["11111111", "1111", "4111", "8111", "111111111111"]),
    # 复核证据里的两份历史样例，v47 及以前用过、v48 实测均已失效
    "-".join(["e01c4a8c", "3b87", "41aa", "bf9d", "c3e030799899"]),
    "-".join(["df152069", "8a2a", "4ccf", "ad08", "d9e87096ec33"]),
}

#: 不能出现在**已发布产物**里的片段（v48）。
#: 与上面的 UUID 检查不同：这里是「前缀也不许」。因为 uuid 前缀虽不足以拿来调用，
#: 但配上「某用户的 token 前 8 位」这种信息，对撞库/社工是有用的。
#: 用 `"-".join` 拼接，避免本文件自己命中 UUID 规则。
FORBIDDEN_FRAGMENTS = [
    "-".join(["a8604", "ec1"]),   # 当前在用 token 的前 8 位（拆开写，本文件不许出现完整前 8 位）
]

#: 二进制/不该扫的扩展名
SKIP_EXT = {
    ".parquet", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico",
    ".woff", ".woff2", ".zip", ".gz", ".pdf", ".pyc",
}

PATTERNS = [
    # UUID v4：8-4-4-4-12，第三段以 4 开头，第四段以 8/9/a/b 开头
    ("UUID 形态凭据", re.compile(
        r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-4[0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\b")),
    # token = "..." / TOKEN: '...' / api_key="..."
    ("token 赋值字面量", re.compile(
        r"(?i)\b(?:token|api[_-]?key|secret|passw(?:or)?d)\b\s*[:=]\s*['\"]([^'\"]{8,})['\"]")),
    # Authorization: Bearer xxxx / 签名串
    ("Authorization 头", re.compile(
        r"(?i)authorization['\"]?\s*[:=]\s*['\"](?:bearer\s+)?([A-Za-z0-9+/=_-]{24,})['\"]")),
]


def tracked_files() -> list[Path]:
    """要检查的文件：git 已跟踪 + 未跟踪但没被 ignore 的。"""
    out: list[Path] = []
    for args in (["ls-files"], ["ls-files", "--others", "--exclude-standard"]):
        r = subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True)
        if r.returncode != 0:
            continue
        for line in r.stdout.splitlines():
            line = line.strip()
            if line:
                out.append(BASE / line)
    # 去重且只留存在且非二进制的
    seen, keep = set(), []
    for p in out:
        if p in seen or not p.is_file():
            continue
        seen.add(p)
        if p.suffix.lower() in SKIP_EXT:
            continue
        # 单个文件超过 2MB 的多半是数据文件，扫它意义不大，还慢
        if p.stat().st_size > 2 * 1024 * 1024:
            continue
        keep.append(p)
    return keep


def scan_file(p: Path) -> list[tuple[int, str, str]]:
    """返回 [(行号, 命中类型, 该行片段)]。"""
    try:
        text = p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []
    found = []
    for i, line in enumerate(text.splitlines(), 1):
        # 0) 硬禁用片段：连前缀都不许（v48）
        for frag in FORBIDDEN_FRAGMENTS:
            if frag in line:
                found.append((i, "禁用片段", line.strip()[:140]))
                break
        if found and found[-1][0] == i:
            continue
        # 明显是注释里讲「这是假 token」的行，交给 ALLOWED 决定，不在这里特判
        for label, pat in PATTERNS:
            for m in pat.finditer(line):
                hit = m.group(1) if m.groups() else m.group(0)
                if hit in ALLOWED:
                    continue
                # 允许占位符/环境变量引用
                if hit.startswith(("$", "%", "{")) or hit.upper() in {"LIXINGER_TOKEN", "TOKEN"}:
                    continue
                found.append((i, label, line.strip()[:140]))
                break
    return found


def check() -> list[str]:
    problems: list[str] = []
    for p in tracked_files():
        for ln, label, snippet in scan_file(p):
            rel = p.relative_to(BASE)
            problems.append(f"{rel}:{ln}  [{label}]  {snippet}")
    return problems


def main() -> int:
    problems = check()
    if not problems:
        print("✓ 未发现凭据明文")
        return 0
    print("✗ 发现凭据明文（这些内容会随 git 公开）：")
    for x in problems:
        print("   ", x)
    print("\n修法：改成从 config.read_token() 或环境变量读，"
          "并把已泄漏的 token 在理杏仁后台作废重发。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
