#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""release.py —— 唯一发布入口（改完就走这一条，杜绝手工逐文件改）

对应约定：「全套里只要有一个文件改动，全套都以这个改动为最新版」。
版本是一次**全量一致快照**，不是逐文件补丁。所以本脚本把
  改文件 → 版本同步 → 自检 → 构建 → 网盘发布 → CHANGELOG → commit → push
串成一条不可跳过的链，任何一步失败即中断，不留半成品。

用法：
  python3 release.py "一句话修订说明"            # 次版本 +1，全套发布
  python3 release.py "一句话修订说明" --ver 25   # 指定版本号
  python3 release.py --check                    # 只自检，不落盘、不提交

硬约束（详见 §〇 与 论证过程记录）：
  1. 版本号唯一真源 = 根目录 `VERSION` 文件（纯整数）。
  2. `release.py` 是唯一自动入口；绕过它手工 `git commit` 会被 pre-commit hook 拦下。
  3. 网盘发布失败 → 不提交、不推送（避免「代码以为发了、文档其实没发」）。

退出码：0 成功 / 1 自检未过 / 2 构建或文档闸门失败 / 3 网盘失败 / 4 git 失败
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import urllib.parse

BASE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

_PUSH_TIMEOUT_DEFAULT = 180.0
PUSH_TIMEOUT_SECONDS = _PUSH_TIMEOUT_DEFAULT
PUSH_TIMEOUT = _PUSH_TIMEOUT_DEFAULT
_ORIGINAL_SUBPROCESS_RUN = subprocess.run

VERSION_FILE = BASE / "VERSION"
MANIFEST = BASE / "manifest.json"
RECORD = BASE / "论证过程记录.md"
PLAN = BASE / "指数投资分析Skill方案.md"
CHANGELOG = BASE / "CHANGELOG.md"
_RECORD_PLACEHOLDER = "（版本同步占位，release 发布时更新）"


def sh(cmd: list[str], check=False):
    r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        print(f"  ✗ {' '.join(cmd)}\n{r.stdout}\n{r.stderr}")
        raise SystemExit(4)
    return r


def git(*a, check=False):
    # -c core.quotepath=false：不把中文路径转成 \346\236\266 八进制转义
    return sh(["git", "-c", "core.quotepath=false", *a], check=check)


def out(*a) -> str:
    return git(*a).stdout.strip()


def _git_paths(*args) -> list[str]:
    """运行返回路径清单的 git 命令：必须带 `-z`，按 NUL 拆分（空格/特殊字符不丢）。

    H-05：旧实现用 `.stdout.split()`，`notes/release note.md` 会被拆成两个假路径。
    这里用二进制输出按 NUL 解析，显式 UTF-8 解码，失败抛 RuntimeError 而非静默空集。
    """
    r = subprocess.run(["git", "-c", "core.quotepath=false", *args],
                       cwd=BASE, capture_output=True)
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {' '.join(args)} 失败（rc={r.returncode}）：{err[:300]}")
    return [chunk.decode("utf-8", errors="surrogateescape")
            for chunk in r.stdout.split(b"\0") if chunk]


def _git_status_entries() -> list[tuple[str, str]]:
    """列出 git status 的 `(XY, path)` 条目（含仅 EOL 变化的已跟踪文件）。

    R-2：`changed_files()` 的 `git diff --name-only` 会把仅 CRLF↔LF 变化的已跟踪
    文件视为无内容差异；但 `git status --porcelain` 会显示 ` M`。暂存时把这些路径
    也 `git add` 刷新索引（等价 blob 不产生 staged 变更），提交后状态才会真正干净。
    M-13：返回状态码，供暂存阶段跳过已暂存删除（`D `）路径，避免 `git add` 128。
    """
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-z",
         "--untracked-files=all", "--no-renames"],
        cwd=BASE, capture_output=True)
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git status 失败（rc={r.returncode}）：{err[:300]}")
    out: list[tuple[str, str]] = []
    for chunk in r.stdout.split(b"\0"):
        if not chunk:
            continue
        s = chunk.decode("utf-8", errors="surrogateescape")
        if len(s) >= 4:
            out.append((s[:2], s[3:]))
    return out


def _git_status_paths() -> list[str]:
    return [p for _xy, p in _git_status_entries()]


def _path_exists_exact(rel: str) -> bool:
    """大小写敏感地核对工作树路径是否存在（逐级比对目录项真实名字）。

    N-新低：Windows 文件系统大小写不敏感，`(base/"release_verify.py").is_file()`
    会把仅大小写改名的 `Release_Verify.py` 误当旧路径仍存在，导致提交后误报
    “HEAD 缺少预期文件”。这里用 os.scandir 的真实 entry.name 精确比对。
    """
    cur = pathlib.Path(BASE)
    parts = pathlib.PurePath(rel).parts
    if not parts:
        return False
    for part in parts:
        try:
            names = {entry.name for entry in os.scandir(cur)}
        except OSError:
            return False
        if part not in names:
            return False
        cur = cur / part
    return cur.is_file()


def read_ver() -> int:
    return int(VERSION_FILE.read_text(encoding="utf-8").strip())


# ---------------------------------------------------------------- 票据自愈

#: 与 sync.py 的 DOCS 保持一致（doc 名 → 文件名）。两处都改才算数，
#: 所以 selfcheck 里有一条断言：本表必须能从 sync.py 的 DOCS 推导出来。
DOC_NAMES = ["指数投资分析Skill方案", "论证过程记录"]


def _ticket_path(doc: str, ext: str) -> pathlib.Path:
    return pathlib.Path("/tmp") / f"_tdrive_{doc}_{ext}.json"


def stale_tickets() -> list[str]:
    """返回「票据声明的大小 ≠ 本地当前大小」的文件名，即需要重取的。

    ⚠️ 这条自愈是 v38 加的，起因是一次真实的发布失败：
      release.py 的流程是
          ① 开头 files0 = changed_files()          ← 文档此刻还是旧大小
          ② append_record() 往记录表追加一行        ← 文档变大
          ③ build_html 重建 .html                  ← 又变大
          ④ sync.py 拿**旧票据**（声明旧大小）去 PUT 新内容
      于是必然报「大小不符：本地 30157，票据 30030」。
      也就是说：**只要这次发布改动了记录/方案正文，系统性地必然卡住**，
      不是偶发的凭证过期。每次都靠人手去重取票据，等于把闸门变成摆设。

      正确做法是「以本地定稿为准，反过来对票据提要求」：
      文档定稿后，凡是票据声明大小与本地不符的，一律重新 file_upload。
    """
    stale = []
    for doc in DOC_NAMES:
        for ext in ("md", "html"):
            local = BASE / f"{doc}.{ext}"
            if not local.exists():
                continue
            tp = _ticket_path(doc, ext)
            if not tp.exists():
                stale.append(f"{doc}.{ext}（缺票据）")
                continue
            try:
                tk = json.loads(tp.read_text(encoding="utf-8"))
            except Exception:                                  # noqa: BLE001
                stale.append(f"{doc}.{ext}（票据损坏）")
                continue
            if str(tk.get("expected_size")) != str(local.stat().st_size):
                stale.append(f"{doc}.{ext}（本地 {local.stat().st_size} / 票据 {tk.get('expected_size')}）")
                continue
            # 大小对了还要看名字对不对得上：票据里写的是 _v37，而这次要发 v39，
            # 传上去就会在网盘里留一份名字是旧版本的「新内容」，比传失败更难发现。
            #
            # v71 补充：**版本要在名字里，但名字不必等于标准名**。
            # v71 为绕开 E92（file_id 与 COS 键稳定错配）改用 `_v71r` / `_v71f`
            # 这类新名字重建对象；原判据只看 `_v71.` 前缀，于是把「实际落库叫 _v71f」
            # 判成「票据与本次定稿不符」而停下。它拦的风险是真的（旧内容塞进新格子），
            # 但判据把「标准名」当成了「版本身份」——换名发布时这个代理就失真。
            # 现在认 `remote_name`（真实对象名），仍强制要求名字里带本次版本号 `_v{N}`，
            # 所以「v38 的内容进 v39 的格子」照样拦得住。
            fn = str(tk.get("remote_name") or tk.get("file_name", ""))
            # 版本身份的判据是「`_v{N}` 后面紧跟的是边界，不是更大的数字」。
            #
            # ⚠️ 原来写的是 `f"_v{v}." in fn`，要求点号紧跟版本号。
            # v71 用 `_v71f.md` 换名发布，点号的前一位是 f，于是被判不符。
            # 但这里真正要防的是「v3 的内容进 v30 的格子」——`_v71.` 这个字面判据
            # 连 `_v710` 都拦不住（`_v71` 是它的前缀），却拦住了合法的 `_v71f`：
            # **判据比风险窄、比现实严，两头都不对**。改成数字边界。
            m_ver = re.search(rf"_v{cur_ver()}(?![\d])", fn)
            if not m_ver or not fn.startswith(doc):
                stale.append(f"{doc}.{ext}（票据文件名是「{fn}」，与本次 v{cur_ver()} 不符）")
    return stale


def pcc_fp() -> str:
    """当前四份文档指纹（**只调用 precommit_check，不在这里重算一遍**）。

    复制一份算法是最容易出的错：两份实现漂移之后，闸门要么永远逼升版，
    要么永远放行——而两种表现都不会报错。
    """
    import precommit_check as pcc
    return pcc.docs_fingerprint(list(pcc.DOC_FILES)) or ""


def record_docs_fingerprint() -> bool:
    """把当前四份文档的指纹写进 manifest.json，并随后重写 version_lock。返回是否成功。

    与 `precommit_check.py` 的 `docs_fingerprint()` **必须同算法同一个文件清单**：
    两处算法一旦漂移，闸门会永远认为「文档变了」，于是每次提交都逼升版；
    或者反过来永远认为「没变」，把真改动放过去。所以这里不各写一份，
    直接复用 precommit_check 的实现，只留一个真正的来源。

    R-01 残余修复：manifest 读写、lock_before 读取等**所有**异常都在本函数内
    捕获并尽力回滚本函数已改的文件；main() 调用处另有 `_restore(backup)` 兜底。
    """
    man = pathlib.Path(MANIFEST)
    man_before: bytes | None = None
    lock_path = pathlib.Path(BASE) / "version_lock.json"
    lock_before: bytes | None = None
    lock_snapshot_taken = False
    lock_attempted = False
    try:
        import precommit_check as pcc
        cur = pcc.docs_fingerprint([d for d in pcc.DOC_FILES])
        if not cur:
            print("  ✗ 文档指纹计算为空（文档缺失或不可读）")
            return False
        m = json.loads(man.read_text(encoding="utf-8"))
        man_before = man.read_bytes()
        import version_consistency
        lock_path = pathlib.Path(version_consistency.LOCK)
        # lock_before 读取异常也在这里捕获：不能等 manifest 写完才炸在外面。
        lock_before = lock_path.read_bytes() if lock_path.is_file() else None
        lock_snapshot_taken = True
        # R-01：本函数是版本定稿链的最后一步（record / CHANGELOG 都已写完）。
        # 在这里立刻按最终文件树重写版本锁，保证直接按公开 helper 顺序调用
        # （sync_version → append_record → append_changelog → record_docs_fingerprint）
        # 之后 version_consistency.check() 就已经通过；main() 之后仍会再写/再校验一次。
        m["docs_sha256"] = cur
        man.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="")
        lock_attempted = True
        version_consistency.write_lock()
    except BaseException as e:  # noqa: BLE001
        print(f"  ✗ 文档指纹/版本锁写入失败：{type(e).__name__}: {e}")
        # 尽力回滚本函数已改的两处，避免“指纹已记账但锁失败”的半状态；
        # main() 外层仍会用完整事务备份做最终恢复。
        try:
            if man_before is not None:
                man.write_bytes(man_before)
        except OSError:
            pass
        try:
            if lock_attempted and lock_snapshot_taken:
                if lock_before is None:
                    lock_path.unlink(missing_ok=True)
                else:
                    lock_path.write_bytes(lock_before)
        except (OSError, NameError, UnboundLocalError):
            pass
        if isinstance(e, KeyboardInterrupt):
            raise
        return False
    return True


def cur_ver() -> int:
    return read_ver()


def _refresh_manifest_docs_sha() -> None:
    """M-16：写锁前把 manifest.docs_sha256 对齐当前方案/记录，满足 write_lock 的强校验。

    `sync_version()` 会修改方案/记录里的版本与日期；旧流程紧接着写锁却未先更新
    manifest 文档指纹，M-16 收紧 write_lock 后必须先同步这一项。后续
    `record_docs_fingerprint()` 会在 append_record/CHANGELOG 定稿后再次记账。
    """
    import precommit_check as pcc
    cur = pcc.docs_fingerprint(list(pcc.DOC_FILES))
    if not cur:
        raise RuntimeError("文档指纹计算为空（方案/记录缺失或不可读），无法写锁")
    man = pathlib.Path(MANIFEST)
    m = json.loads(man.read_text(encoding="utf-8"))
    if m.get("docs_sha256") == cur:
        return
    m["docs_sha256"] = cur
    man.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8", newline="")


def changed_files() -> list[str]:
    """已改动 + 未跟踪（排除忽略项）。路径按 NUL 解析，支持含空格/中文/特殊字符文件名。"""
    staged = set(_git_paths("diff", "--cached", "--name-only", "-z", "--no-renames"))
    unstaged = set(_git_paths("diff", "--name-only", "-z", "--no-renames"))
    untracked = set(_git_paths("ls-files", "--others", "--exclude-standard", "-z"))
    return sorted(staged | unstaged | untracked)


# ---------- 版本同步（锚点式，找不到锚点即报错） ----------
def sync_version(new: int) -> None:
    """把 new 同步到 VERSION / manifest / 方案版本行与尾注 / 记录版本行。

    写操作分散在 4 个文件上，任何一个锚点脱靶都要让整批回滚——
    否则会出现「VERSION 已是 31、方案还写着 30」的半成品版本，比直接失败更难查。
    """
    # R-01：事务范围覆盖所有会被写入的载体 —— VERSION/manifest/SKILL/方案/记录、
    # docs_current 生成的全部文档与自动块（README/AGENTS/AUTO/WORKBUDDY/TOKEN 等）、
    # version_lock.json 以及构建产物 HTML。任何一步异常都整体还原后重新抛出；
    # docs_current.write_all / version_consistency.write_lock 失败不再只告警继续。
    snap = _snapshot_version_files()
    try:
        _sync_version_unsafe(new)
        # 生成类文档随版本自动重写，README/AGENTS/AUTO/TOKEN 不再手动漂移。
        import docs_current
        docs_current.write_all()
        # M-14：bump_version 只调用 sync_version；必须先补记录版本表占位行，
        # 否则 release 预检 gate_docs 的 Checker 会报“记录版本表缺少第 N 行”。
        # release 正式 append_record(new, note) 会把占位行幂等更新为真实说明。
        append_record(new, _RECORD_PLACEHOLDER)
        _refresh_manifest_docs_sha()
        import version_consistency
        version_consistency.write_lock()
    except BaseException:
        _restore(snap)
        raise


def _sync_version_unsafe(new: int) -> None:
    prev = int(VERSION_FILE.read_text(encoding="utf-8").strip()) if VERSION_FILE.is_file() else new
    # 同一版本重复同步必须逐字节幂等；真正升版时才把所有版本日期刷新为发布日。
    release_date = dt.date.today().isoformat() if new != prev else None
    vtext = f"{new}\n"
    if not VERSION_FILE.is_file() or VERSION_FILE.read_text(encoding="utf-8") != vtext:
        VERSION_FILE.write_text(vtext, encoding="utf-8", newline="")

    # v78：SKILL.md 的 frontmatter `version:` 也是对外版本载体，旧实现漏同步，
    # 实测长期停在 v56 而 VERSION 已到 v77（跨平台装载时平台读的是 SKILL.md）。
    skill = BASE / "SKILL.md"
    if skill.is_file():
        _s = skill.read_text(encoding="utf-8")
        _m = re.search(r"(?m)^version:\s*(\d+)\s*$", _s)
        if not _m:
            raise ValueError("SKILL.md frontmatter 缺少 `version: N` 行，无法同步版本")
        if int(_m.group(1)) != int(new):
            _s2 = re.sub(r"(?m)^version:\s*\d+\s*$", f"version: {new}", _s, count=1)
            skill.write_text(_s2, encoding="utf-8", newline="")

    mf_raw = MANIFEST.read_text(encoding="utf-8")
    orig_mf = json.loads(mf_raw)
    mf = dict(orig_mf)
    mf["version"] = new
    if release_date is not None:
        # L-03：只有真正升版才刷新 manifest.date；同版本重复同步必须保留旧日期，
        # 否则跨日重跑会把 manifest 改成今天、方案/记录仍是旧日期（破坏幂等并报漂移）。
        mf["date"] = release_date
    if mf != orig_mf:
        MANIFEST.write_text(json.dumps(mf, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8", newline="")

    for p, pats in (
        (PLAN, [
            # 首行：`**版本 65**（2026-10-19）`
            # ⚠️ v65（E82）：原来把「`**（日期）`」整段写进第 3 组，回写时原样带回，
            #    于是**日期永远是旧的**。更糟的是第一次同步就把格式变成
            #    `**版本 65**（2026-10-19）`，而正则要求版本号与 `**（` 之间没有别的东西；
            #    若文档里已被写成 `**版本 65 （2026-...）` 这类带空格的形态就再也匹配不上，
            #    抛「锚点未命中」——一次能过、二次就崩，是最难查的那种。
            #    现在第 3 组只捕获 `**`，日期用回填函数现取当天。
            # ⚠️ v69（E89）：加 `head` 标记——这一条只管第 3 行，替换后立刻用哨兵遮住，
            #    免得下一条尾注正则又来抢它。详见下面尾注那段的说明。
            (r"^(\*\*版本\s*)(\d+)(\*\*)（(\d{4}-\d{2}-\d{2})）", "head_date", "head"),
            # 尾注：`*版本 **30**（2026-10-18）。...*`
            # ⚠️ v30 实测两个坑：
            #  ① 原正则写成 `(\*版本\s*\*\*)(\d+)`，要求「版本」后紧跟两个星号；
            #     实际尾注在「版本」与 `**` 之间还有一个空格 → **永远匹配不上**，
            #     每次发布只静默告警，尾注版本一直停在旧值。
            #  ② 改用 `[^\d\n]{0,4}` 放宽后能命中了，但它把 `**` 一起吞进第 1 组，
            #     回写 `{g1}{new}{g3}` 时星号就少了一个，`*版本 **30**` → `*版本 30**`。
            # 现在第 1 组**显式把结尾的 `**` 包进捕获**，保证回写后星号数量不变。
            # ⚠️ v65（E82）再修一次：原正则 `(\*版本\s*\*\*)` 要求「版本」与 `**` 之间
            #    只有空白，而实际尾注是 `*版本 **65**（…）*` —— 星号、空格、星号。
            #    `\s*` 吃掉了空格，接着要求 `**`，但下一个字符是 `*`（单个），于是失败。
            #    这是第二次在同一行栽倒（第一次是 E30 的「版本后多一个空格」）。
            #    现在允许 0–2 个星号 + 任意空白 + 2 个星号。
            # ⚠️ v69（E89）第四次栽在同一行，而且这次是**上面放宽的代价**：
            #    `\*{0,2}` 让这个「尾注」正则**也能匹配第 3 行** `**版本 69**（日期）`
            #    —— 它从第二个 `*` 开始，`\*{0,2}` 恰好吃掉一个 `*`。
            #    于是 `count=1` 命中的是第 3 行，把刚写好的新版本号又写了一遍，
            #    而真正的尾注**一直不动**。现象极具迷惑性：
            #    `sync_version()` 报「同步成功」，VERSION=70、第 3 行=70、**尾注=69**，
            #    随后 `sync.py` 报「方案尾注版本 v69 与正文 v70 不符」，看起来像两条正则
            #    各管一行、其中一条脱节了，实际上它们抢同一行。
            #    试过加否定前瞻 `(?![\s\S]*\\*版本…)`：面对第 3 行时前瞻**自己就是**
            #    那个「后面的版本」，条件不成立，单行场景下过滤不掉。
            #    修法不是继续调正则，而是**消除抢行**：先单独替换第 3 行并用哨兵遮住，
            #    再在剩余文本里只换一次。判据也从「换完有没有变」改成
            #    「除哨兵外还剩几个 `*版本 N**（日期）`」，再断言必须恰好 1 个。
            #    —— 一条正则同时服务两种位置，本身就是错的。
            # ⚠️ v69（E89 第五轮，同一条正则的**第二个**坑）：写成 `(?<!\*)\*(版本…)` 后，
            #    那个开头的 `*` **落在所有捕获组之外**。回写用 `g1+g2+g3`，星号就此丢失：
            #    `*版本 **69**（…）*` → `版本 **69**（…）*`，行首少一个 `*`。
            #    更坑的是它**不报错**——替换确实发生了，只是替换掉了一部分不该替换的东西；
            #    随后「除首版本行外恰好 1 个尾注」的计数断言读到 0 个（因为 `*` 没了，
            #    后顾断言 `(?<!\*)` 挡不住、但开头已不是 `*`，正则不再命中），
            #    才把这件事兜出来。**计数断言救的其实是这个 bug，不是抢行。**
            #    修法：把 `\*` 并进第 1 组 —— 凡是「匹配到但不回写」的字符，
            #    都是下一次丢字符的定时炸弹。
            (r"(?<!\*)(\*版本\s*\*{0,2}\s*)(\d+)(\*\*（)(\d{4}-\d{2}-\d{2})(）)", "inline_date"),
        ]),
        (RECORD, [
            (r"^(>\s*\*\*版本\s*)(\d+)(\*\*（)(\d{4}-\d{2}-\d{2})(）)", "inline_date"),
        ]),
    ):
        orig_txt = p.read_text(encoding="utf-8")
        txt = orig_txt
        miss = []
        #: 第 3 行（首版本行）先摘出来单独处理，处理完再放回。
        #  ⚠️ v69（E89）为什么必须是「摘出+放回」而不是「替换+哨兵占位」：
        #    先用哨兵整行替换，等于把那一行原来的内容（`**版本 70**（日期）`）**丢了**，
        #    之后 `txt.replace(哨兵, "")` 只能把它还原成**空行**。
        #    试了三个版本才看明白——问题不在正则，在「哨兵没有携带原内容」。
        head_line = ""
        _n_before = len(txt.split("\n"))
        if p is PLAN:
            _lines = txt.split("\n")
            for _i, _ln in enumerate(_lines):
                if re.match(r"^\*\*版本\s*\d+\*\*（\d{4}-\d{2}-\d{2}）\s*$", _ln):
                    head_line = _ln
                    # ⚠️ v69（E89）第四轮才对：摘出时**连同其后紧跟的一个空行一起摘**。
                    #    只摘行本身，原位会留下空行；放回时要么多一个空行、要么少一个，
                    #    取决于补不补。而「补不补」在不同上下文下答案不同 —— 这是无解的。
                    #    连空行一起摘，再连空行一起放回，行数天然守恒，不需要任何补偿逻辑。
                    del _lines[_i]
                    if _i < len(_lines) and _lines[_i] == "":
                        del _lines[_i]
                    break
            if head_line:
                txt = "\n".join(_lines)
        for pat, mode, *flags_extra in pats:

            def _rep(m, _mode=mode):
                if _mode == "head_date":
                    return f"{m.group(1)}{new}{m.group(3)}（{release_date or m.group(4)}）"
                if _mode == "inline_date":
                    return f"{m.group(1)}{new}{m.group(3)}{release_date or m.group(4)}{m.group(5)}"
                return f"{m.group(1)}{new}{m.group(3)}"

            if "head" in flags_extra:
                # 首版本行已摘出：只改写它，不参与下面「正文里还剩几个」的计数
                if not head_line:
                    miss.append(pat + "（正文里找不到首版本行）")
                    continue
                head_line = re.sub(pat, _rep, head_line, count=1)
                continue

            new_line = re.sub(pat, _rep, txt, count=1, flags=re.M)
            # ⚠️ v65（E82）第三次栽在同一处，这次是判据错：
            #    原来用 `new_line == txt` 判「没命中」。可当目标版本号**已经等于**文档里的值时，
            #    替换结果与原文逐字节相同 → 被误判成「正则脱节」并抛错回滚。
            #    于是 `sync_version(65)` 在 VERSION=65 时永远失败，而这个错误信息
            #    指向的是正则，不是真相 —— 与 E64「把失败归因给外部」同一形状。
            #    现在先看「有没有匹配」再谈「有没有变」：没匹配才是真的脱节。
            if not re.search(pat, txt, flags=re.M):
                miss.append(pat)
            txt = new_line
        if miss:
            # ⚠️ v30 教训（E41）：这里原来只 print 一句告警就继续走，发布照常成功，
            # 尾注版本号静静停在旧值，而 selfcheck 的「四方一致」查不到尾注。
            # **告警被当成噪音，等于没有校验**。锚点脱靶说明正则与文档格式已脱节，
            # 必须当错误：抛出去让 main() 回滚版本号，逼着人来修正则。
            raise RuntimeError(
                f"{p.name} 版本锚点未命中 {len(miss)} 个（正则已与文档格式脱节）："
                + "；".join(miss))
        if p is PLAN:
            # ⚠️ v69（E89）：光「命中过」不够 —— 上面那条抢行 bug 就是「两条都命中了，
            #    但都打在同一个地方」。摘掉首版本行后，正文里应当**恰好剩一个**版本行（尾注）。
            #    0 个说明尾注格式又变了；≥2 个说明同一行被写了两遍。
            rest = [m for m in re.finditer(
                r"(?<!\*)(\*版本\s*\*{0,2}\s*)\d+(\*\*（\d{4}-\d{2}-\d{2}）)",
                txt, flags=re.M)]
            if len(rest) != 1:
                raise RuntimeError(
                    f"{p.name} 版本行数量异常：除首版本行外应恰好 1 个（尾注），实际 {len(rest)} 个。"
                    f"命中的位置说明正则与文档结构已脱节，请人工确认后再发。")
            if not head_line:
                raise RuntimeError(f"{p.name} 缺首版本行（打开即见版本号的那一行）")
            # 放回首版本行：位置是「标题行之后、第一条引用/首个二级标题之前」。
            # ⚠️ v69（E89）实测：不要用 `re.sub(r"\n{3,}", "\n\n")` 全局压空行——
            #    那会把正文里作者故意留的空行一起吃掉（首次实测就少了 1 行）。
            #    摘出时只会在原位留一个空行，所以只清理**插入点前后**的两处即可。
            _rest_lines = txt.split("\n")
            _at = next((k for k, ln in enumerate(_rest_lines)
                        if ln.startswith(">") or ln.startswith("##")), 1)
            # 放回：版本行 + 紧跟一个空行（与摘出时的形状镜像）
            _rest_lines.insert(_at, head_line)
            _rest_lines.insert(_at + 1, "")
            _joined = "\n".join(_rest_lines)
            if len(_joined.split("\n")) != _n_before:
                raise RuntimeError(
                    f"{p.name} 首版本行放回后行数变了（{_n_before} → "
                    f"{len(_joined.split(chr(10)))}），拒绝写盘")
            txt = _joined
        if txt != orig_txt:
            p.write_text(txt, encoding="utf-8", newline="")

    # v471：业务口径规约也是版本载体；只同步标题下的首版本行。
    domain = BASE / "指数投资分析口径规约：定义-判定-应用-验证.md"
    if domain.is_file():
        _d_old = domain.read_text(encoding="utf-8")
        _d_pat = r"^(\*\*版本\s*)(\d+)(\*\*（(\d{4}-\d{2}-\d{2})）)"
        _m = re.search(_d_pat, _d_old, flags=re.M)
        if not _m:
            raise RuntimeError("指数投资分析口径规约：定义-判定-应用-验证.md 缺首版本行：**版本 N**（YYYY-MM-DD）")
        _d_new = re.sub(
            _d_pat,
            lambda m: f"{m.group(1)}{new}{m.group(3)}" if release_date is None
            else f"{m.group(1)}{new}**（{release_date}）",
            _d_old, count=1, flags=re.M)
        if _d_new != _d_old:
            domain.write_text(_d_new, encoding="utf-8", newline="")


def append_record(new: int, note: str) -> None:
    """记录版本表追加一行；同版本幂等，占位行可被 release 正式说明更新。"""
    txt = RECORD.read_text(encoding="utf-8")
    rows = list(re.finditer(r"^\|\s*\*\*(\d+)\*\*\s*\|.*$", txt, re.M))
    if not rows:
        print("  ⚠️  记录版本表未找到，跳过追加")
        return
    for m in rows:
        if int(m.group(1)) != int(new):
            continue
        if note and note != _RECORD_PLACEHOLDER and _RECORD_PLACEHOLDER in m.group(0):
            line = f"| **{new}** | — | {note} |"
            RECORD.write_text(txt[:m.start()] + line + txt[m.end():],
                              encoding="utf-8", newline="")
        return
    last = rows[-1]
    insert_at = last.end()
    if insert_at < len(txt) and txt[insert_at] == "\n":
        insert_at += 1
        line = f"| **{new}** | — | {note} |\n"
    else:
        line = f"\n| **{new}** | — | {note} |"
    txt = txt[:insert_at] + line + txt[insert_at:]
    RECORD.write_text(txt, encoding="utf-8", newline="")


def append_changelog(new: int, note: str, files: list[str]) -> None:
    if not CHANGELOG.exists():
        CHANGELOG.write_text("# 变更日志\n\n", encoding="utf-8", newline="")
    txt = CHANGELOG.read_text(encoding="utf-8")
    # H-06：同版本重试必须幂等——已有 `## v{new}` 条目标题就不再追加第二份。
    if re.search(rf"(?m)^## v{new}(?!\d)", txt):
        return
    body = "\n".join(f"- `{f}`" for f in files) or "- （无文件改动）"
    entry = (
        f"## v{new} · {dt.date.today().isoformat()}\n\n"
        f"{note}\n\n"
        f"改动文件：\n{body}\n\n"
    )
    # 插在第一条版本标题之前；没有标题（新文件）才放到文件开头。
    # 不能用第一个 "\n\n" 切：当文件没有顶部说明、第一条就是 "## vN" 时，
    # 那样会把上一条的标题和正文拆开（本次清理真实踩中）。
    first = re.search(r"(?m)^## v\d+\b", txt)
    if first:
        updated = txt[:first.start()] + entry + txt[first.start():]
    else:
        # L-08：全新 / 仅标题的 CHANGELOG 没有 `## vN` 锚点。必须保留前导 `#` 标题
        # 与空行的原有顺序，把首条插在它们之后（旧实现是 entry + txt，条目跑到
        # `# 变更日志` 之前，重建/归档后会得到颠倒的文件）。
        m_prefix = re.match(
            r"\A(?:\ufeff)?(?:#[^\n]*(?:\n|$)|[ \t]*(?:\n|$))*", txt)
        prefix = m_prefix.group(0) if m_prefix else ""
        rest = txt[len(prefix):]
        if prefix.endswith("\n\n"):
            sep = ""
        elif prefix.endswith("\n"):
            sep = "\n"
        elif prefix:
            sep = "\n\n"
        else:
            sep = ""
        updated = prefix + sep + entry + rest
    CHANGELOG.write_text(updated, encoding="utf-8", newline="")


# ---------- 闸门 ----------
def _selfcheck_child_env() -> dict:
    """低09：内部 selfcheck 固定保留 ✗/✓ 符号输出（不继承用户的 IIA_NO_EMOJI=1）。"""
    env = {**os.environ}
    env["IIA_NO_EMOJI"] = ""
    return env


def _is_selfcheck_fail_line(line: str) -> bool:
    s = line.strip()
    return s.startswith("✗") or s.startswith("[X]")


def gate_selfcheck(*, allow_version_drift: bool = False) -> bool:
    """跑 selfcheck。`allow_version_drift=True` 时**只忽略版本不一致那两条**。

    ⚠️ 为什么需要这个开关（v29 实测到的死锁）：
      原流程是「前置自检 → 版本同步 → 同步后再自检」。但前置自检时
      VERSION 还是旧值，而 sync_version 之前任何内容改动都已经落盘——
      只要这次改动了内容文件，前置自检必然报「版本三方不一致」，
      **release.py 永远迈不过第一步**。等价于自己把自己锁死：
      只有「改动正好不触发版本检查」时才发布得出去。

      正确性并没有被放宽：版本一致性在 sync_version **之后**还会再检一次
      （下面第 ⑤ 步），那一次是不带开关的严格模式。所以这里放开，
      只是把「版本不一致」这一个已知的、马上就要被修掉的中间态放行，
      其余所有检查（回归、方案结构、架构完整性）一条都不放过。
    """
    print("── ① 自检 ──")
    # v62：**通过也要说话**。
    # v60 修「失败不说理由」时把输出整段吞了，只留失败时的 ✗ 行——于是成功时
    # 终端上只有光秃秃一行「── ① 自检 ──」，什么都不印，退出码 0。
    # 人在那一刻无法区分「7 项全过」和「selfcheck 根本没跑起来」。
    # 这与「跳过 ≠ 通过」是同一条纪律的反面：**不打印，就等于没说**。
    if not allow_version_drift:
        # v60：不再把子进程的 stdout 直接漏给终端然后只回一个 False。
        # v60 第一次发布时终端上是「同步后自检未通过，已回滚版本号。」——
        # **具体哪一项没过，一个字都没留下**，只能手工再跑一次 selfcheck.py 才知道。
        # 捕获之后把 ✗ 行原样打出来：失败必须自带理由，否则等于没报。
        try:
            r = subprocess.run([sys.executable, str(BASE / "selfcheck.py")],
                               cwd=BASE, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=3600,
                               env=_selfcheck_child_env())
        except subprocess.TimeoutExpired:
            print("  ✗ 自检超时，未通过")
            return False
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ 自检无法执行：{type(e).__name__}: {e}")
            return False
        out = (r.stdout or "") + (r.stderr or "")
        fails = [ln.strip() for ln in out.splitlines() if _is_selfcheck_fail_line(ln)]
        for ln in fails:
            print("  " + ln)
        if r.returncode != 0:
            if not fails:
                print("  ✗ selfcheck 整体失败，但没有输出 ✗ 行——请直接跑 python3 selfcheck.py 查看")
            print(f"  ✗ 自检未通过（{len(fails)} 项失败，见上）")
        else:
            # 成功时把**末尾的汇总段**印出来（`通过 N / 失败 0` 与 5 项 ✓），
            # 让人一眼看到「跑了、过了、过的是哪几项」。
            # 只取最后一个「通过 N / 失败 0」之后的部分：那之前的是各测试文件的
            # 分项计数，对发布决策没有信息量，全打出来反而淹掉重点。
            lines = [l.strip() for l in out.splitlines()]
            cut = max((i for i, l in enumerate(lines) if l.startswith("通过")), default=-1)
            for s in lines[cut:]:
                if s.startswith(("通过", "✓")):
                    print("  " + s)
            print("  ✓ 自检通过（退出码 0）")
        return r.returncode == 0
    try:
        r = subprocess.run([sys.executable, str(BASE / "selfcheck.py")],
                           cwd=BASE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=3600,
                           env=_selfcheck_child_env())
    except subprocess.TimeoutExpired as e:
        print("  ✗ 自检预检超时，未通过（不允许放行）")
        return False
    except Exception as e:  # noqa: BLE001
        print(f"  ✗ 自检预检无法执行：{type(e).__name__}: {e}")
        return False
    out = (r.stdout or "") + (r.stderr or "")
    lines = out.splitlines()
    fail_lines = [ln.strip() for ln in lines if _is_selfcheck_fail_line(ln)]
    crash_evidence = [ln.strip() for ln in lines
                      if ("Traceback (most recent call last)" in ln
                          or "自检异常终止" in ln
                          or "Fatal Python error" in ln)]
    # 版本类失败：真实 selfcheck 的 ✗ 行且含“版本”；异常终止行不算版本类。
    version_fails = [ln for ln in fail_lines
                     if "版本" in ln and "自检异常终止" not in ln]
    bad = [ln for ln in fail_lines if ln not in version_fails]
    print("  （预检模式：忽略版本不一致，awaiting 第 ④ 步同步）")
    for ln in lines:
        if ln.strip().startswith(("✓", "✗", "[OK]", "[X]", "[!]", "自检")):
            if "版本" not in ln:
                print(ln)
            else:
                body = re.sub(r"^(?:✗|\[X\])\s*", "", ln.strip())
                print(f"  ⋯ 跳过（待同步）：{body}")
    if crash_evidence:
        print("  ✗ 自检预检发现异常/崩溃证据，不允许放行")
        for ln in crash_evidence[:8]:
            print("    " + ln)
        return False
    if r.returncode != 0:
        # probe F + R-1：非零退出必须区分“仅版本漂移（真实 selfcheck 返回 1）”
        # 与“崩溃/截断/其它失败”。只有可解析且计数自洽、全部失败都是版本类时
        # 才允许预检放行；后续第 ④b 同步注册副本、同步后严格自检仍会复核。
        m_count = re.search(r"自检未通过[：:]\s*(\d+)\s*项错误", out)
        declared = int(m_count.group(1)) if m_count else None
        only_version = (
            r.returncode == 1
            and bool(fail_lines)
            and bool(version_fails)
            and not bad
            and declared is not None
            and declared == len(fail_lines) == len(version_fails)
        )
        if only_version:
            print("  ⋯ 预检仅发现版本类失败，允许继续到第 ④ 步同步（同步后严格自检仍会拦截其它问题）")
            return True
        reasons: list[str] = []
        if r.returncode != 1:
            reasons.append(f"退出码 {r.returncode} 不是 selfcheck 的版本漂移失败码 1")
        if not fail_lines:
            reasons.append("没有输出 ✗ 失败行（可能被强杀/解释器崩溃/输出为空）")
        if bad:
            reasons.append(f"存在 {len(bad)} 条非版本类失败")
        if declared is None:
            reasons.append("缺少可解析的『自检未通过：N 项错误』计数行")
        elif declared != len(fail_lines):
            reasons.append(f"计数行声明 {declared} 项错误，但实际解析到 {len(fail_lines)} 条 ✗ 行（输出可能被截断）")
        print(f"  ✗ 自检预检子进程非零退出（rc={r.returncode}），无法证明只有版本漂移，不允许放行："
              + "；".join(reasons))
        tail = [ln.strip() for ln in lines if ln.strip()][-8:]
        for ln in tail:
            print("    " + ln)
        if not tail:
            print("    （没有输出——可能被强杀或解释器崩溃）")
        return False
    if bad:
        print("  ✗ 存在非版本类失败，见上")
        return False
    return True


def _print_dir_hint() -> None:
    """把网盘目录 ID 打出来——人申请票据时第一个要填的就是它。

    v59 加。在此之前，`dir_id` 从来没被持久化过，于是每次发布都要
    「猜一次 → 撞 11510 → 再猜」；而 `release.py` 自己也只能说
    「需重新 file_upload 拿票据」，说不出往哪个目录传。
    """
    p = BASE / ".tdrive.json"
    if not p.is_file():
        print("  网盘目录：.tdrive.json 不存在，dir_id 无从得知（**不要猜**，见方案 L10e）")
        return
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:                                   # noqa: BLE001
        print(f"  网盘目录：.tdrive.json 读不出来（{type(e).__name__}）")
        return
    did = d.get("dir_id")
    if did:
        print(f"  网盘目录 dir_id = {did}（来自 .tdrive.json，已由 dir_list 确认）")
    else:
        print("  网盘目录 dir_id 为空——按 .tdrive.json 里的说明补齐，不要反解 COS path")


def gate_docs(publish: bool, dry_run: bool = False,
              already_uploaded: bool = False) -> bool:
    """跑 sync.py 这道闸门，失败时**把真实原因打出来**。

    v33 之前这里是 `subprocess.run(args)` —— sync.py 的输出直通终端，看着没毛病。
    问题出在调用方：`release.py` 自己又包了一层，真正失败时用户只看到
    「文档闸门预检未通过，未改动任何文件」这一句，而上面刷过去的几十行里
    **到底哪条检查红了**，得往上翻屏才找得到。上一版发布时我就是这么被卡住、
    最后手工绕过闸门提交的——**闸门挡了人却不说为什么，等于逼人绕过闸门**。

    所以改成：既直通输出（照样能看到全过程），又把末尾若干行捕获下来，
    失败时以「失败原因」为标题重印一遍，并带上退出码。
    """
    print("\n── ② 文档闸门（检查 → 构建 → 上传 → 核对）──")
    args = [sys.executable, str(BASE / "sync.py")]
    if already_uploaded:
        # v52：一条票据只能 PUT 一次（E43），所以「先传后核」是必需的分步方式。
        # 这里的「跳过上传」并不降低标准——第 5 步核对还在，网盘上到底是不是
        # 这一份，仍然只由 dir_list 说了算。
        args.append("--already-uploaded")
    elif not publish or dry_run:
        args.append("--dry-run")
        if dry_run:
            print("  （前置播检：只到构建，不上传）")
        else:
            print("  （--no-publish：只到构建，不上传）")
    r = subprocess.run(args, cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (r.stdout or "") + (r.stderr or "")
    # 直通：让完整过程照常出现在终端上，不因为要捕获就藏起来
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    if r.returncode != 0:
        tail = [ln for ln in out.strip().splitlines() if ln.strip()][-12:]
        print("\n  ✗ 文档闸门失败，退出码 " + str(r.returncode))
        print("  ── 失败原因（sync.py 末尾 12 行）──")
        for ln in tail:
            print("  " + ln)
        hint = {
            1: "检查未通过：看上面 ❌ 那几行，通常是版本漂移或文档与代码不符。",
            2: "构建失败：HTML 没生成出来，看 build 报错。",
            3: "上传未成功：多数是票据缺失或过期，需重新 file_upload 拿票据。",
            4: "落库核对不一致：PUT 成功 ≠ 网盘上是这一份。重取票据（一票只能 PUT 一次）再传，"
               "然后用 dir_list 结果跑 verify_remote.py。",
            5: "核对环节没跑：已经上传（或声明已上传）却拿不到 dir_list。带上 "
               "--already-uploaded 重跑，并先用 dir_list 结果落到 /tmp/_tdrive_list.json。",
        }.get(r.returncode)
        if hint:
            print("  → " + hint)
    return r.returncode == 0



# ---------------------------------------------------------------- 版本文件快照

_GENERATED_DOC_NAMES = ("README.md", "AGENTS.md", "AUTO.md", "WORKBUDDY.md",
                         "TOKEN-恢复指引.md")


def _version_files():
    """release/sync_version/收尾写锁实际会改动的全部文件（R-01 事务备份范围）。

    含 VERSION / manifest / 方案 / 记录 / CHANGELOG / SKILL.md / docs_current 生成文档 /
    两份 HTML 构建产物 / version_lock.json。路径从当前 `BASE` 与模块常量推导（不缓存），
    测试把模块指到隔离副本时备份/恢复也覆盖副本内真实文件。
    """
    base = pathlib.Path(BASE)
    paths = [pathlib.Path(VERSION_FILE), pathlib.Path(MANIFEST), pathlib.Path(PLAN),
             pathlib.Path(RECORD), pathlib.Path(CHANGELOG)]
    names = ["SKILL.md", "指数投资分析Skill方案.html", "论证过程记录.html",
             "docs/release_reviews.jsonl",
             *_GENERATED_DOC_NAMES]
    try:
        import docs_current
        names.extend(n for n in docs_current.TEMPLATES if n not in names)
    except Exception:  # noqa: BLE001
        pass
    paths.extend(base / n for n in names)
    lock_path = base / "version_lock.json"
    try:
        import version_consistency
        candidate = pathlib.Path(version_consistency.LOCK)
        if candidate.parent.resolve() == base.resolve():
            lock_path = candidate
    except Exception:  # noqa: BLE001
        pass
    paths.append(lock_path)
    out, seen = [], set()
    for p in paths:
        key = str(p.resolve())
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def _snapshot_version_files() -> dict:
    """记录版本相关文件的原始字节，供失败回滚。**不存在的文件记为 None**。

    存在但读不出来时直接报错（fail-closed）：把读失败伪装成 None 会让 `_restore`
    删除一个本来存在的文件。
    """
    snap = {}
    for p in _version_files():
        if not p.is_file():
            snap[p] = None
            continue
        try:
            snap[p] = p.read_bytes()
        except OSError as e:
            raise RuntimeError(f"无法备份 {p}：{type(e).__name__}: {e}") from e
    return snap


def _restore(snap: dict) -> bool:
    """把备份还原；返回是否全部成功。失败项逐条报告，不再静默吞掉。"""
    ok = True
    for p, data in snap.items():
        try:
            if data is None:
                if p.is_file() or p.is_symlink():
                    p.unlink()
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
        except OSError as e:
            ok = False
            print(f"  ✗ 回滚失败 {p}：{type(e).__name__}: {e}")
    return ok


def _registration_dir() -> pathlib.Path | None:
    """外部技能注册副本目录（install.step_register 实际写入的位置）。"""
    try:
        import install
        home = getattr(install, "SKILLS_HOME", None)
        sid = getattr(install, "SKILL_ID", "index-investment-analysis")
        if home is None:
            home = pathlib.Path.home() / ".codebuddy" / "skills"
        return pathlib.Path(home) / str(sid)
    except Exception:  # noqa: BLE001
        return None


def _snapshot_registration() -> dict | None:
    """R-01 残余：快照外部注册副本目录内现有文件，供失败时真实回滚。

    step_register 写的是 `SKILL.md`、`.points_to`（当前这两个）且不在仓库内，
    之前的 `_restore(backup)` 只能回滚仓库文件，导致仓库 vN / 注册副本 vN+1
    的半版本。这里快照实际目录内全部文件，并在恢复时删除注册阶段新增的文件。
    """
    target = _registration_dir()
    if target is None:
        return None
    snap = {"target": target, "dir_existed": target.is_dir(), "files": {}}
    if target.is_dir():
        for p in sorted(target.rglob("*")):
            try:
                if p.is_file() and not p.is_symlink():
                    snap["files"][p] = p.read_bytes()
            except OSError as e:
                raise RuntimeError(f"无法备份注册副本 {p}：{type(e).__name__}: {e}") from e
    return snap


def _registration_needs_sync(new: int) -> bool:
    """M-14：注册副本存在且版本≠目标时，即使 new==old（bump_version 后）也要同步。"""
    target = _registration_dir()
    if target is None:
        return False
    skill = target / "SKILL.md"
    if not skill.is_file():
        # 未安装注册副本时沿用旧行为：仅升版流程 (new != old) 会创建它；
        # 同版本重跑不凭空安装。
        return False
    try:
        text = skill.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    m = re.search(r"(?m)^version:\s*(\d+)\s*$", text)
    if not m:
        return True
    try:
        return int(m.group(1)) != int(new)
    except ValueError:
        return True


def _restore_registration(snap: dict | None) -> bool:
    if not snap:
        return True
    target = pathlib.Path(snap["target"])
    files = snap["files"]
    ok = True
    # 先删注册阶段新写入的文件（snapshot 里没有的），再还原旧文件
    if target.is_dir():
        for p in sorted(target.rglob("*")):
            try:
                if p.is_file() or p.is_symlink():
                    if p not in files:
                        p.unlink()
            except OSError as e:
                ok = False
                print(f"  ✗ 回滚注册副本失败 {p}：{type(e).__name__}: {e}")
    for p, data in files.items():
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        except OSError as e:
            ok = False
            print(f"  ✗ 回滚注册副本失败 {p}：{type(e).__name__}: {e}")
    if not snap.get("dir_existed") and target.is_dir():
        try:
            for d in sorted((d for d in target.rglob("*") if d.is_dir()), reverse=True):
                try:
                    d.rmdir()
                except OSError:
                    pass
            target.rmdir()
        except OSError:
            pass
    return ok


def _restore_all(backup: dict, reg_backup: dict | None) -> bool:
    ok_repo = _restore(backup)
    ok_reg = _restore_registration(reg_backup)
    return ok_repo and ok_reg


def _git_toplevel() -> pathlib.Path | None:
    try:
        r = subprocess.run(["git", "-C", str(BASE), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode != 0 or not (r.stdout or "").strip():
            return None
        return pathlib.Path(r.stdout.strip()).resolve()
    except OSError:
        return None


def _git_index_snapshot() -> dict | None:
    """H-06：暂存前快照 .git/index 字节，失败时恢复索引/暂存状态（不留半暂存）。"""
    try:
        if _git_toplevel() != pathlib.Path(BASE).resolve():
            return None
        r = subprocess.run(["git", "-C", str(BASE), "rev-parse", "--absolute-git-dir"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode != 0:
            return None
        gd = pathlib.Path(r.stdout.strip())
        if not gd.is_absolute():
            gd = (pathlib.Path(BASE) / gd).resolve()
        idx = gd / "index"
        if idx.is_file():
            return {"path": idx, "existed": True, "data": idx.read_bytes()}
        return {"path": idx, "existed": False, "data": None}
    except (OSError, ValueError):
        return None


def _restore_git_index(snap: dict | None) -> bool:
    if not snap:
        return True
    p = pathlib.Path(snap["path"])
    try:
        if snap.get("existed"):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(snap.get("data") or b"")
        elif p.is_file():
            p.unlink()
        return True
    except OSError as e:
        print(f"  ✗ 回滚 git 索引失败：{type(e).__name__}: {e}")
        return False


def _verify_staged(expected: set[str]) -> tuple[bool, list[str]]:
    """H-05：提交前核对索引包含全部预期改动、且没有未暂存/未跟踪非忽略残留。"""
    try:
        staged = set(_git_paths("diff", "--cached", "--name-only", "-z", "--no-renames"))
        unstaged = set(_git_paths("diff", "--name-only", "-z", "--no-renames"))
        untracked = set(_git_paths("ls-files", "--others", "--exclude-standard", "-z"))
    except Exception as e:  # noqa: BLE001
        return False, [f"无法核对暂存区：{type(e).__name__}: {e}"]
    problems: list[str] = []
    missing = sorted(expected - staged)
    extra = sorted(staged - expected)
    if missing:
        problems.append("预期改动未进入暂存区：" + "、".join(missing[:10]))
    if extra:
        problems.append("暂存区出现预期外的改动：" + "、".join(extra[:10]))
    if unstaged:
        problems.append("仍有未暂存改动：" + "、".join(sorted(unstaged)[:10]))
    if untracked:
        problems.append("仍有未跟踪（非忽略）文件：" + "、".join(sorted(untracked)[:10]))
    return not problems, problems


def _verify_committed(expected: set[str], head_before: str | None) -> tuple[bool, list[str]]:
    """H-05：提交后核对 HEAD 含全部预期文件、工作树干净、HEAD 锁与工作区锁一致。"""
    problems: list[str] = []
    try:
        head_now = out("rev-parse", "HEAD")
    except Exception as e:  # noqa: BLE001
        return False, [f"无法读取 HEAD：{type(e).__name__}: {e}"]
    if not head_now or (head_before and head_now == head_before):
        problems.append("提交后 HEAD 未变化（疑似未产生新提交）")
    # R-2：不用原始 `git status --porcelain` 判脏（仅 CRLF↔LF 的已跟踪文件会显示 M
    # 但 git diff 认为无内容差异）。统一按内容差异 + 未跟踪非忽略文件校验。
    try:
        unstaged = _git_paths("diff", "--name-only", "-z", "--no-renames")
        staged_diff = _git_paths("diff", "--cached", "--name-only", "-z", "--no-renames")
        untracked = _git_paths("ls-files", "--others", "--exclude-standard", "-z")
    except Exception as e:  # noqa: BLE001
        unstaged, staged_diff, untracked = [], [], []
        problems.append(f"无法核对提交后工作区状态：{type(e).__name__}: {e}")
    if unstaged:
        problems.append("提交后仍有未提交的真实内容改动：" + "、".join(sorted(unstaged)[:10]))
    if staged_diff:
        problems.append("提交后仍有未提交的暂存改动：" + "、".join(sorted(staged_diff)[:10]))
    if untracked:
        problems.append("提交后仍有未跟踪（非忽略）文件：" + "、".join(sorted(untracked)[:10]))
    try:
        head_paths = set(_git_paths("ls-tree", "-r", "--name-only", "-z", "HEAD"))
    except Exception as e:  # noqa: BLE001
        head_paths = set()
        problems.append(f"无法列出 HEAD 文件：{type(e).__name__}: {e}")
    base = pathlib.Path(BASE)
    missing = [p for p in sorted(expected)
               if _path_exists_exact(p) and p not in head_paths]
    if missing:
        problems.append("HEAD 缺少预期文件：" + "、".join(missing[:10]))
    try:
        rb = subprocess.run(["git", "show", "HEAD:version_lock.json"],
                            cwd=BASE, capture_output=True)
        if rb.returncode != 0:
            problems.append("HEAD 中缺少 version_lock.json")
        elif rb.stdout != (base / "version_lock.json").read_bytes():
            problems.append("HEAD 的 version_lock.json 与工作区锁不一致")
    except OSError as e:
        problems.append(f"无法读取 HEAD 锁：{type(e).__name__}: {e}")
    return not problems, problems


def _undo_new_commit(head_before: str | None) -> bool:
    if head_before:
        r = git("reset", "--mixed", "-q", head_before)
        return r.returncode == 0
    r = git("update-ref", "-d", "HEAD")
    return r.returncode == 0


def verify_version_lock() -> bool:
    """完整校验 version_lock 与最终文件树/版本载体/文档指纹一致。"""
    try:
        import version_consistency
        ok, msgs, _info = version_consistency.check()
    except (Exception, SystemExit) as e:  # noqa: BLE001
        print(f"  ✗ version_lock 一致性校验无法执行：{type(e).__name__}: {e}")
        return False
    if not ok:
        print("  ✗ version_lock 一致性校验失败：")
        for m in msgs:
            print("    - " + m)
        return False
    print("  ✓ version_lock 与最终文件树/版本载体/文档指纹一致")
    return True


def finalize_version_lock() -> bool:
    """R-01：全部载体/记录/CHANGELOG/文档指纹写完后重写锁并校验。

    写锁异常必须让发布失败（返回 False 由调用方回滚），不再只告警继续。
    """
    try:
        import version_consistency
        version_consistency.write_lock()
    except (Exception, SystemExit) as e:  # noqa: BLE001
        print(f"  ✗ version_lock 写入失败：{type(e).__name__}: {e}")
        return False
    return verify_version_lock()


def gate_release_governance(files: list[str], old: int, new: int,
                            reviewed_by: str = "", reviewed_note: str = "") -> tuple[bool, dict]:
    """发布治理闸门（v480）：人工审阅签字 + 行为/规则改动的文档与新报告证据。"""
    import release_gates
    return release_gates.preflight(BASE, files, old, new, reviewed_by, reviewed_note)


def record_release_review(version: int, info: dict) -> bool:
    """把本次人工审阅签字写入发布记录（由 release.main 在事务备份后调用）。"""
    import release_gates
    return release_gates.record_review(BASE, version, info)


def main():
    ap = argparse.ArgumentParser(description="唯一发布入口")
    ap.add_argument("note", nargs="?", default="", help="一句话修订说明")
    ap.add_argument("--ver", type=int, default=None, help="指定版本号（缺省次版本+1）")
    ap.add_argument("--check", action="store_true", help="只自检")
    ap.add_argument("--no-publish", action="store_true", help="跳过网盘上传")
    ap.add_argument("--already-uploaded", action="store_true",
                    help="四份文档已上传并 confirm，只做落库核对（v52，用于分步发布）")
    ap.add_argument("--no-push", action="store_true", help="只提交不推送")
    ap.add_argument("--reviewed-by", default="", help="审阅人姓名（仅本方案有实质修改的发布必填；当前只接受 用户（仓库所有者），且不能是 git 作者本人）")
    ap.add_argument("--review-note", default="", help="人工审阅结论/核对说明（仅本方案有实质修改的发布必填）")
    ap.add_argument("--listing", action="store_true",
                    help="只取网盘四份文档所在目录的全量清单，输出到 /tmp/_tdrive_list.json")
    args = ap.parse_args()

    if args.listing:
        # 为什么要做成子命令：核对（verify_remote）唯一的输入是 dir_list 的返回体，
        # 而这份返回体此前是**手拼**的 —— v64 收尾时我拉了根目录 11 项 + 子目录 5 项
        # 拼在一起，里面刚好残留一对旧尺寸的同名文件，核对器于是报「网盘上是旧对象」，
        # 而真相是这四份文档已经不在那个目录了（E80）。
        # 手拼清单的人既不知道目录对不对，也不知道自己拼漏没拼漏；
        # 唯一可信的做法是让工具原样吐出来，再由 listing_is_complete() 自证完整性。
        import json
        import verify_remote

        p = pathlib.Path(verify_remote.LISTING_PATH)
        print(f"目标目录 dir_id = {verify_remote.DEFAULT_DIR_ID}")
        print(f"清单文件        = {p}")
        print("取法：tdrive.dir_list(dir_id=%s, limit=20) 的**原始返回**原样存盘"
              % verify_remote.DEFAULT_DIR_ID)
        print("     （返回里的 next_cursor 必须为空、total_num 必须等于条目数，否则核对会拒收）")
        if not p.is_file():
            print(f"\n✗ 还没有 {p}，无法核对")
            return 1
        listing = json.loads(p.read_text(encoding="utf-8"))
        ok, why = verify_remote.listing_is_complete(listing)
        print(("\n✓ " if ok else "\n✗ ") + f"清单完整性：{why}")
        sizes = verify_remote.remote_sizes(listing)
        print(f"  解析出 {len(sizes)} 个条目")
        for k, v in sorted(sizes.items()):
            print(f"    {k:<32} {v:>9}")
        return 0 if ok else 5

    if args.check:
        # ⚠️ --check 是「发布前预演」，必须**比真发布多管一步**，不是少管一步。
        #    v63 之前这里只跑 ① 自检：文档闸门（②：检查 → 构建 → 上传 → 核对）
        #    一次都没跑过，于是 `--check` 全绿、真发布挂在第 ②步 —— 预演比实战干净，
        #    这种预演比没有预演更费人（E79）。
        #    现在 ① ② 都跑，且 ② 用 dry_run（只检查与构建，不上传）。
        if not gate_selfcheck():
            return 1
        print()
        if not gate_docs(publish=False, dry_run=True):
            print("\n文档闸门预检未通过。")
            return 2
        return 0

    try:
        files0 = changed_files()
    except Exception as e:  # noqa: BLE001
        print(f"无法读取改动清单：{type(e).__name__}: {e}")
        return 4
    if not files0:
        print("无改动可发布。")
        return 0
    print(f"检测到 {len(files0)} 个文件改动")

    old = read_ver()
    new = args.ver or (old + 1)

    # ⚠️ 版本号跳号修复（v24→v26 漏掉 v25 的教训）：
    # 原实现是先 sync_version(new) 把 VERSION 写成 new，再做自检/文档闸门；
    # 一旦后面失败就直接 return，但 VERSION 已经落到 new。下次运行 read_ver()
    # 读到 new，再加 1 变 new+2 —— 版本号凭空跳过一格。
    #
    # 现在的顺序：**所有只读前置检查（自检、闸门）全部通过之后，才动版本号**。
    # 这样任何中途失败都不会留下半成品版本。
    print("\n── ③ 前置检查（只读，不改任何文件）──")
    gov_ok, gov_info = gate_release_governance(
        files0, old, new, args.reviewed_by, args.review_note)
    if not gov_ok:
        print("\n发布治理闸门未通过，未改动任何文件。修好后重跑。")
        return 5
    if not gate_selfcheck(allow_version_drift=True):
        print("\n自检未通过，未改动任何文件。修好后重跑。")
        return 1
    if not gate_docs(publish=False, dry_run=True):
        print("\n文档闸门预检未通过，未改动任何文件。")
        return 2

    note = args.note or "（未填写说明）"
    print(f"\n版本：v{old} → v{new}")

    # R-01：从这里开始进入同一事务。备份必须在**任何写操作之前**完成，范围覆盖
    # VERSION/manifest/SKILL/方案/记录/生成文档/HTML/CHANGELOG/version_lock.json。
    # 之后任何一步失败都整体还原，避免“VERSION 回退了但 SKILL/生成文档/锁还在新版”。
    try:
        backup = _snapshot_version_files()
    except Exception as e:  # noqa: BLE001
        print(f"\n  ✗ 版本事务备份失败，未改动任何文件：{type(e).__name__}: {e}")
        return 1
    reg_backup: dict | None = None

    if not record_release_review(new, gov_info):
        ok_restore = _restore(backup)
        print("  ✗ 写人工审阅记录失败" + ("，已回滚" if ok_restore else "，回滚未完成"))
        return 5

    # ④ 版本同步（此时才有写操作；且先备份，失败可回滚）
    #
    # ⚠️ `new == old` 是合法输入，不是错误：用它把「已经改好内容、只差上传」
    #    的那一版发出去。这条路径必须显式支持，否则会卡死：
    #    带 --ver N 重跑 → 内容里已是 N → 版本身份同步找不到「旧值→新值」
    #    的落点（`(\d+)` 抓到的是 N 本身，替换等于没换）→ 报「锚点未命中」
    #    → 回滚 → 永远发不出去。
    if new == old:
        print(f"\n── ④ 版本同步 ──")
        print(f"  ⋯ 版本号就是 v{new}（--ver 指定与当前一致），跳过身份同步")
        try:
            append_record(new, note)
        except Exception as e:                               # noqa: BLE001
            ok_restore = _restore(backup)
            print(f"  ✗ 记录同步失败{'已回滚' if ok_restore else '，回滚未完成'}："
                  f"{type(e).__name__}: {e}")
            return 1
    else:
        print("\n── ④ 版本同步 ──")
        try:
            sync_version(new)
            append_record(new, note)
        except (Exception, SystemExit) as e:                  # noqa: BLE001
            ok_restore = _restore(backup)
            print(f"  ✗ 同步失败{'已回滚' if ok_restore else '，回滚未完成'}："
                  f"{type(e).__name__}: {e}")
            return 1
        print(f"  ✓ VERSION / manifest / 方案 / 记录 已同步到 v{new}（含日期）")

    # ④b 同步技能注册副本（v60 补）
    #
    # ⚠️ 这一步**必须在 ⑤ 自检之前**，否则每次发布都必然失败：
    #    `check_register()` 要求「注册副本 version == VERSION」，
    #    而刚把 VERSION 改成 new 时，注册副本里还写着 old —— 必然红。
    #    v60 第一次跑就是这么卡住的：升到 v60 → 立刻自检 → 报注册副本 v59 →
    #    回滚。报错信息还建议「跑一次 python3 install.py」，
    #    而 problem 恰恰是**发布流程本身没做这件事**，不是人忘了做。
    #
    #    这与 v58 那次「检查项写进闸门 ≠ 检查项有效」是同一类：检查是对的，
    #    修的是流程顺序。注册副本是**第五处版本载体**，`sync_version()`
    #    只管前四处（VERSION/manifest/方案/记录），第五处由这里负责。
    if new != old or _registration_needs_sync(new):
        try:
            reg_backup = _snapshot_registration()
        except Exception as e:  # noqa: BLE001
            ok_restore = _restore(backup)
            print(f"  ✗ 注册副本快照失败，未改动任何文件"
                  f"{'（仓库已回滚）' if ok_restore else '（仓库回滚未完成）'}："
                  f"{type(e).__name__}: {e}")
            return 1
        try:
            import install as _install  # noqa: PLC0415
            _install.step_register(BASE)
            print(f"  ✓ 技能注册副本已同步到 v{new}")
        except (Exception, SystemExit) as e:  # noqa: BLE001
            ok_restore = _restore_all(backup, reg_backup)
            print(f"  ✗ 注册副本同步失败{'已回滚' if ok_restore else '，回滚未完成'}："
                  f"{type(e).__name__}: {e}")
            return 1

    # ⑤ 同步后再自检一次，抓版本漂移
    try:
        selfcheck_ok = gate_selfcheck()
    except (Exception, SystemExit) as e:  # noqa: BLE001
        selfcheck_ok = False
        print(f"  ✗ 同步后自检异常：{type(e).__name__}: {e}")
    if not selfcheck_ok:
        ok_restore = _restore_all(backup, reg_backup)
        print("\n同步后自检未通过，" + ("已回滚全部版本文件。" if ok_restore
                                       else "回滚未完成，请检查上面的失败项。"))
        return 1

    # ⑥ 文档闸门（真正构建 + 上传）
    #   上传前先确认票据指向**本次**要发的版本和**定稿后**的字节数。
    #
    #   ⚠️ 两道校验的目的不同，缺一不可：
    #     · 大小不同 → 票据内容对不上，PUT 上去会被 sync.py 判「大小不符」；
    #     · 名字不同 → 能把 v39 的内容传进一个叫 v40 的格子，网盘里留个假版本，
    #                  比传失败更难发现。我自己就把 want 写成过 `_39.` 少了 v。
    #
    #   ⚠️ **停下时要说清「怎么才能不停」**：
    #     重取票据时必须带 `--ver {new}`，否则版本号会再 +1、记录再变、
    #     刚取的票据又作废 —— v38/v39 连卡两次都是这么来的。
    if not args.no_publish:
        try:
            stale = stale_tickets()
        except (Exception, SystemExit) as e:  # noqa: BLE001
            ok_restore = _restore_all(backup, reg_backup)
            print(f"\n  ✗ 票据检查异常{'，已回滚' if ok_restore else '，回滚未完成'}："
                  f"{type(e).__name__}: {e}")
            return 3
        if stale:
            print("\n── ⑥a 票据与本次定稿不符，上传前停下（网盘未被污染）──")
            for s in stale:
                print(f"  ✗ {s}")
            print("\n  重新取票据（**一步到位**，v59 起不再需要手工拼 JSON）：")
            print("    python3 mk_ticket.py --batch <<'EOF'")
            print("    <file_upload 返回的 JSON，一行一份，顺序：方案md 方案html 记录md 记录html>")
            print("    EOF")
            print("  再带 --ver 原样重跑：")
            print(f"    python3 release.py {args.note!r} --ver {new}")
            print("  ⛔ 必须带 --ver：不带会再 +1，文档再变，刚取的票据又作废。")
            print(f"  票据 file_name 需为 <文档名>_v{new}.<扩展名>，expected_size 用本地当前字节数"
                  f"（mk_ticket.py 会自己按本地实际字节数写，不用手填）。")
            _print_dir_hint()
            ok_restore = _restore_all(backup, reg_backup)
            print("  （本地版本文件与外部注册副本已回滚" + ("）" if ok_restore
                                                        else "失败，请检查）"))
            return 3
    try:
        docs_ok = gate_docs(publish=not args.no_publish,
                            already_uploaded=args.already_uploaded)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        docs_ok = False
        print(f"\n  ✗ 文档闸门执行异常：{type(e).__name__}: {e}")
    if not docs_ok:
        # 失败即事务回滚，不留下本地半成品版本；若网盘已部分上传，下次完整
        # 重跑会重新构建并覆盖/核对，绝不提交未对齐的树。
        ok_restore = _restore_all(backup, reg_backup)
        print("\n文档闸门未通过，未提交。" + ("本地版本文件已回滚。" if ok_restore
                                             else "回滚未完成，请检查上面的失败项。"))
        if not args.no_publish:
            print("  注意：若网盘已有部分上传，请按提示重新取票后以 --ver "
                  f"{new} 重跑，确保网盘与本地最终一致。")
        return 2

    # ⑥ CHANGELOG → ⑥c 文档指纹 → ⑥d 最终写锁并校验
    #   ⚠️ 这里必须**重新取一次**改动清单。开头的 files0 是进闸门之前的快照，
    #   而 ④ 改 VERSION/manifest/记录、② 的 build_html 改 .html 都发生在它之后。
    #   用 files0 去 `git add` 会漏掉记录、方案、HTML —— 提交出来的版本
    #   代码是新的、文档是旧的，本地看着对、clone 下来对不上。
    try:
        append_changelog(new, note, changed_files())
    except Exception as e:  # noqa: BLE001
        ok_restore = _restore_all(backup, reg_backup)
        print(f"\n  ✗ CHANGELOG 追加失败{'已回滚' if ok_restore else '，回滚未完成'}："
              f"{type(e).__name__}: {e}")
        return 1

    # ⑥c 记文档指纹（v71）
    #
    # 为什么记在这里：`precommit_check.py` 第①道闸门要判断「这次改动算不算内容改动」。
    # 判据不能是「改了哪些文件」（白名单必漏），只能是「四份文档的字节变没变」。
    # 指纹在全部文档/记录写完之后记；随后最终写锁必须覆盖它（R-01）。
    # --no-publish 也记本地指纹并重写锁，保证“成功返回 0 后本地树与锁一致”。
    try:
        fp_ok = record_docs_fingerprint()
    except (Exception, SystemExit) as e:  # noqa: BLE001
        fp_ok = False
        print(f"\n  ✗ 文档指纹/版本锁流程异常：{type(e).__name__}: {e}")
    if not fp_ok:
        ok_restore = _restore_all(backup, reg_backup)
        print("\n  ✗ 文档指纹/版本锁写入失败"
              + ("，已回滚。" if ok_restore else "，回滚未完成。"))
        return 4
    print(f"  ✓ 文档指纹已记账 {pcc_fp()[:12]}…")

    # ⑥d R-01：锁必须在 VERSION/SKILL/生成文档/方案/记录/CHANGELOG/文档指纹/HTML
    # 全部定稿之后重写；写锁/校验失败一律失败并整体回滚。
    if not finalize_version_lock():
        ok_restore = _restore_all(backup, reg_backup)
        print("\n  ✗ 版本锁收尾失败，未提交"
              + ("，全部版本文件已回滚。" if ok_restore else "，回滚未完成。"))
        if not args.no_publish:
            print("  注意：若网盘已上传新版，请重新取票后以 --ver "
                  f"{new} 重跑，确保最终一致。")
        return 1

    # ⑦ commit
    #
    # ⚠️ `--no-publish` 在这里必须**拒绝提交**（v41 踩过）。
    #    它的语义是「只验证到构建，不发布」。可是原来的实现只在闸门那一步
    #    跳过上传，后面照样 commit + push —— 于是出现过「代码说 v41，
    #    网盘上还是 v40」的分裂：文档内容在仓库里已经变了，网盘那份没变，
    #    而 README / 方案都声称「网盘是发布的唯一去处」。
    #    这种分裂比直接报错糟糕得多，因为**两个地方都看起来正常**。
    if args.no_publish:
        print("\n── ⑦ 提交 ──")
        print("  ⛔ --no-publish 已指定：本次只做了构建验证，**不提交、不推送**。")
        print("     理由：提交即代表「已发布」，而网盘还没收到这一版，会造成")
        print("     「仓库是 v{}、网盘还是旧版」的分裂。".format(new))
        print("     要真正发布，去掉 --no-publish 重跑（可配 --ver 保持版本号）。")
        return 0
    print("\n── ⑦ 提交 ──")
    # ⚠️ v73：这里曾经是 `staged = [f for f in changed_files() if f != "VERSION"]`
    #   ——把 VERSION 从暂存清单里剔掉了，而**没有任何注释说明为什么**。
    #   实测后果（v73 发布时撞到）：提交里 VERSION 还是 72，工作区是 73，
    #   `git status` 留一条 `M VERSION` 的红字。也就是说
    #   **「发布 v73」这个提交在仓库里自称 v72**——恰恰是这段代码上面的注释
    #   最想避免的那种分裂（「代码说 v41、网盘还是 v40」），只是这次分裂在
    #   版本号这一个字节上，更难看出来。
    #   无 hook、无 .gitignore、`git add VERSION` 单独跑完全正常，
    #   排除 VERSION 是纯人为的。所以恢复成「改动即暂存」，并用
    #   `test_release_commit_includes_version` 钉住——这条不能再靠人眼。
    # 提交前再复核一次锁（R-01）：防止收尾之后有外部改动/漏写使锁再次过期。
    if not verify_version_lock():
        ok_restore = _restore_all(backup, reg_backup)
        print("  ✗ 提交前版本锁复核失败，未提交"
              + ("，已回滚。" if ok_restore else "，回滚未完成。"))
        return 1
    # H-05/H-06：暂存前记录 HEAD 与 .git/index 字节，失败时恢复索引/暂存状态。
    try:
        head_before = out("rev-parse", "HEAD") if _git_toplevel() == pathlib.Path(BASE).resolve() else ""
        index_backup = _git_index_snapshot()
        staged = changed_files()
        expected = set(staged)
        # R-2：把仅 EOL 变化但 git status 显示的已跟踪文件一并刷新索引；
        # 它们不会进入 staged diff（等价 blob），只让提交后工作区真正干净。
        status_entries = _git_status_entries()
        status_paths = {p for _xy, p in status_entries}
        # M-13：已暂存删除（索引 D、工作树已无该路径）不能再 git add（paths 128）；
        # 它已经正确处于待提交状态，保留即可。未暂存的工作树删除（" D"）仍会 add。
        skip_paths = {p for xy, p in status_entries
                      if xy[:1] == "D" and not _path_exists_exact(p)}
    except Exception as e:  # noqa: BLE001
        ok_restore = _restore_all(backup, reg_backup)
        print(f"  ✗ 暂存前核对失败{'，已回滚' if ok_restore else '，回滚未完成'}："
              f"{type(e).__name__}: {e}")
        return 4
    for f in sorted((expected | status_paths) - skip_paths):
        r_add = git("add", "--", f)
        if r_add.returncode != 0:
            ok_restore = _restore_all(backup, reg_backup)
            ok_index = _restore_git_index(index_backup)
            print(f"  ✗ 暂存失败 {f!r}（git 返回 {r_add.returncode}），未提交：")
            raw_add = ((r_add.stdout or "") + (r_add.stderr or "")).strip()
            for ln in (raw_add.splitlines()[-8:] if raw_add else ["（git 没有输出）"]):
                print("    " + ln)
            print("  → 已回滚版本文件与暂存区" if (ok_restore and ok_index)
                  else "  → 回滚未完成，请检查上面的失败项/索引")
            return 4
    r_rm = git("rm", "--cached", "-r", "--ignore-unmatch", ".sync_state.json")
    if r_rm.returncode != 0:
        _restore_all(backup, reg_backup)
        ok_index = _restore_git_index(index_backup)
        print("  ✗ 清理 .sync_state.json 暂存项失败，未提交")
        return 4
    ok_staged, staged_problems = _verify_staged(expected)
    if not ok_staged:
        ok_restore = _restore_all(backup, reg_backup)
        ok_index = _restore_git_index(index_backup)
        print("  ✗ 提交前索引校验失败，未提交：")
        for p in staged_problems:
            print("    - " + p)
        print("  → 已回滚版本文件与暂存区" if (ok_restore and ok_index)
              else "  → 回滚未完成，请检查上面的失败项/索引")
        return 4
    r = git("commit", "-m", f"release: v{new} {note}")
    if r.returncode != 0:
        # ⚠️ v72：这里原来只印「✗ 提交失败（见上）」。
        # 但 `git commit` 的输出被 `git()` 捕获在 `r` 里，**根本没打到屏幕上**，
        # 于是「见上」见的是空气——一条失败信息，不含任何失败原因。
        # 实测撞到：发布链一路 ✓ 到这一步，只留一句「提交失败」，
        # 手工跑同样的 `git add -A && git commit` 却成功，人只能靠猜。
        #
        # 这和 v70 修过的「报错指错方向」是同一种病，只是更彻底：
        # 那个是方向错，这个是**没有方向**。失败必须带上原始输出。
        print("  ✗ 提交失败，git 的原话如下：")
        raw = ((r.stdout or "") + (r.stderr or "")).strip()
        for ln in (raw.splitlines()[-12:] if raw else ["（git 没有输出——退出码 "
                                                      f"{r.returncode}）"]):
            print("    " + ln)
        print("  → 常见原因：pre-commit 钩子拦截 / user.name 未配置 / 索引被锁")
        ok_restore = _restore_all(backup, reg_backup)
        ok_index = _restore_git_index(index_backup)
        print("  → 提交失败已回滚版本文件/注册副本/暂存区" if (ok_restore and ok_index)
              else "  → 提交失败后回滚未完成，请检查上面的失败项/索引")
        if not args.no_publish:
            print("  注意：文档闸门此前可能已上传新版；修复后请重新取票并以 --ver "
                  f"{new} 重跑，确保网盘与本地最终一致。")
        return 4
    ok_commit, commit_problems = _verify_committed(expected, head_before)
    if not ok_commit:
        print("  ✗ 提交后校验失败：")
        for p in commit_problems:
            print("    - " + p)
        undone = _undo_new_commit(head_before)
        ok_restore = _restore_all(backup, reg_backup)
        ok_index = _restore_git_index(index_backup)
        print("  → 已撤销本次提交并回滚版本文件/索引" if (undone and ok_restore and ok_index)
              else "  → 提交后回滚未完成，请人工核对 HEAD/索引/工作树")
        return 4
    print(f"  ✓ {out('rev-parse', '--short', 'HEAD')}")

    # ⑧ push
    if args.no_push:
        print("\n（--no-push，未推送）")
        return 0
    # 推送前再复核一次锁：提交钩子/外部并发若改动了树，锁过期必须停下。
    if not verify_version_lock():
        print("  ✗ 推送前版本锁复核失败，未推送。")
        return 4
    if not out("remote"):
        print("\n  未配置 origin，仅本地提交。用 gsync.py remote <url> 设置后重试。")
        return 0
    print("\n── ⑧ 推送 ──")
    ok, detail = push_to_origin()
    if not ok:
        print("  ✗ 推送失败")
        for ln in detail.strip().splitlines()[-6:]:
            print("    " + ln)
        print("  → 上面是 git 的原话。别猜，按它改：")
        print("     · 'could not read Username' = origin 没带凭证，见下方 push_url()")
        print("     · 'non-fast-forward' / 'rejected' = 远端确实有新提交，先 pull --rebase")
        return 4
    print(f"  ✓ 已推送 v{new}")

    # ⑨ 远端回读校验（v244）
    # git push 是原子的；但推送成功不等于远端五处版本载体一致。
    # 任何一项不一致都必须让 release 失败，不能报“发布成功”。
    try:
        import release_verify
        issues = release_verify.verify_remote()
    except Exception as e:  # noqa: BLE001
        issues = [f"release_verify 无法执行：{type(e).__name__}: {e}"]
    if issues:
        print("\n── ⑨ 远端一致性校验 ──")
        print("  ✗ 远端发布不完整：")
        for x in issues:
            print("   ", x)
        print("  → 发布不算成功；补齐后重跑 release.py。")
        return 5
    print("  ✓ 远端 VERSION/manifest/方案/记录/SKILL/文档指纹一致")
    # 检查点自动同步：可用 IIA_AUTO_SYNC=0 关闭；失败只告警，不把已发布版本判失败。
    try:
        if os.environ.get("IIA_AUTO_SYNC", "1") != "0":
            r = subprocess.run([sys.executable, str(BASE / "sync_checkpoint.py"),
                                "--apply", "--allow-delete", "--quiet"],
                               cwd=str(BASE), timeout=600)
            if r.returncode != 0:
                print("  ⚠️ 检查点同步未完成，请运行 python sync_checkpoint.py --check")
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ 检查点同步异常：{type(e).__name__}: {e}")
    return 0


def _gitee_credentials() -> tuple[str, str] | None:
    """凭据来源：GITEE_TOKEN（用户名默认 rising-of-the-dragon）或 ~/.gitee_credential。"""
    tok = os.environ.get("GITEE_TOKEN", "").strip()
    user = "rising-of-the-dragon"
    if not tok:
        cred = pathlib.Path.home() / ".gitee_credential"
        if cred.is_file():
            try:
                txt = cred.read_text(encoding="utf-8-sig", errors="replace").strip()
            except OSError:
                txt = ""
            cm = re.search(r"https://([^:/@]+):([^@]+)@", txt)
            if cm:
                user, tok = cm.group(1), cm.group(2)
    if not tok:
        return None
    return user, tok


def _gitee_https_push_target() -> tuple[str, str, str] | None:
    """仅 HTTPS + gitee.com + 有 env/file token 时返回 (清洁URL, user, token)。"""
    url = _git_out("remote", "get-url", "origin") or ""
    try:
        u = urllib.parse.urlsplit(url)
        if u.scheme.lower() != "https":
            return None
        if (u.hostname or "").lower() != "gitee.com":
            return None
        port = u.port  # 可能因非法端口抛 ValueError
    except ValueError:
        return None
    parts = [p for p in u.path.split("/") if p]
    if len(parts) != 2:
        return None
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    port_part = f":{port}" if port and port != 443 else ""
    clean = f"https://gitee.com{port_part}/{owner}/{repo}.git"
    cred = _gitee_credentials()
    if cred is None:
        return None
    return clean, cred[0], cred[1]


def push_url() -> str | None:
    """返回清洁 Gitee HTTPS URL——仅当 origin 是 Gitee HTTPS 且有 env/file token。

    M-15：无 token、SSH/scp 式、URL 内嵌凭据、非 Gitee 一律返回 None，让
    push_to_origin 回落 `git push origin HEAD` 使用 origin 自身认证（SSH key /
    URL 内嵌凭据 / credential helper）；端口按 urlsplit 解析，不再把端口当 owner。
    """
    target = _gitee_https_push_target()
    return target[0] if target else None


def _push_env_without_token() -> dict:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    env.pop("GITEE_TOKEN", None)
    return env


def _push_env_and_secrets() -> tuple[dict, list[str]]:
    """构造只给子进程的认证环境；返回 (env, 需要脱敏的密钥列表)。

    凭据只进入子进程 env 的 `GIT_CONFIG_VALUE_*`（http.extraHeader），不写 argv、
    不写 `.git/config`、不改 `os.environ`；原始 GITEE_TOKEN 从子进程 env 移除。
    """
    env = _push_env_without_token()
    cred = _gitee_credentials()
    if cred is None:
        return env, []
    user, tok = cred
    auth = base64.b64encode(f"{user}:{tok}".encode("utf-8")).decode("ascii")
    header = f"Authorization: Basic {auth}"
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        n = 0
    env["GIT_CONFIG_COUNT"] = str(n + 1)
    env[f"GIT_CONFIG_KEY_{n}"] = "http.extraHeader"
    env[f"GIT_CONFIG_VALUE_{n}"] = header
    return env, [tok, auth, header]


def _redact_secrets(text: str, secrets: list[str]) -> str:
    out = text or ""
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, "***")
    return out


def _git_out(*args) -> str:
    try:
        r = subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (r.stdout or "").strip()


def _kill_process_tree(proc) -> None:
    """低13：Windows 用 taskkill /T 杀整棵进程树；POSIX 杀进程组。失败再 kill 直接子进程。"""
    if os.name == "nt":
        try:
            rr = subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                capture_output=True, timeout=10)
            if rr.returncode == 0:
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:  # noqa: BLE001
        pass


def _run_git_push_tree(argv: list[str], env: dict,
                       timeout: float) -> tuple[int | None, str, bool]:
    """低13：临时文件替代 PIPE + Popen.wait(timeout) + 进程树终止，给出硬超时上界。

    Windows 上孙进程继承 PIPE 会让 `subprocess.run(timeout)` 的 communicate 多等
    很久；这里不读 PIPE，超时后 taskkill /T 杀树并直接读取临时文件中的已写输出，
    不会被孙进程句柄拖住。返回 `(rc或None, 输出, 是否超时)`。
    """
    stdout_f = tempfile.TemporaryFile(mode="w+b")
    stderr_f = tempfile.TemporaryFile(mode="w+b")
    try:
        kwargs: dict = {"cwd": BASE, "stdin": subprocess.DEVNULL,
                        "stdout": stdout_f, "stderr": stderr_f, "env": env}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(argv, **kwargs)
        timed_out = False
        rc: int | None = None
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc)
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        stdout_f.seek(0)
        stderr_f.seek(0)
        text = (stdout_f.read().decode("utf-8", errors="replace")
                + stderr_f.read().decode("utf-8", errors="replace"))
        return rc, text, timed_out
    finally:
        try:
            stdout_f.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            stderr_f.close()
        except Exception:  # noqa: BLE001
            pass


def push_to_origin(timeout: float | None = None) -> tuple[bool, str]:
    """推送当前 HEAD；凭据经子进程环境注入，argv/stdout/stderr 均不含 token。

    M-15：仅当 push_url() 给出清洁 Gitee HTTPS（origin 为 Gitee HTTPS 且确有
    env/file token）才用该 URL + env 认证；其余情况回落 `git push origin HEAD`
    并在子进程 env 中移除 GITEE_TOKEN，保留 SSH / URL 内嵌凭据 / credential helper。
    低13：默认 180s（PUSH_TIMEOUT_SECONDS），可传 timeout 便于短时测试；
    使用进程树终止 + 临时文件避免 Windows 管道被子孙进程拖长。
    """
    if timeout is None:
        if PUSH_TIMEOUT_SECONDS != _PUSH_TIMEOUT_DEFAULT:
            timeout = PUSH_TIMEOUT_SECONDS
        elif PUSH_TIMEOUT != _PUSH_TIMEOUT_DEFAULT:
            timeout = PUSH_TIMEOUT
        else:
            timeout = _PUSH_TIMEOUT_DEFAULT
    limit = float(timeout)
    url = push_url()
    if url:
        env, secrets = _push_env_and_secrets()
        argv = ["git", "push", url, "HEAD"]
    else:
        env = _push_env_without_token()
        secrets = []
        argv = ["git", "push", "origin", "HEAD"]
    try:
        if subprocess.run is not _ORIGINAL_SUBPROCESS_RUN:
            # 测试注入可能替换 subprocess.run；沿用旧路径以保持捕获兼容。
            try:
                r = subprocess.run(argv, cwd=BASE, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace",
                                   timeout=limit, env=env)
                rc = r.returncode
                detail = (r.stdout or "") + (r.stderr or "")
                timed_out = False
            except subprocess.TimeoutExpired as e:
                rc = None
                timed_out = True
                detail = ""
                for stream in (e.stdout, e.stderr):
                    if stream:
                        if isinstance(stream, bytes):
                            stream = stream.decode("utf-8", errors="replace")
                        detail += "\n" + stream
        else:
            rc, detail, timed_out = _run_git_push_tree(argv, env, limit)
    except Exception as e:  # noqa: BLE001
        return False, _redact_secrets(f"git push 异常：{type(e).__name__}: {e}", secrets)
    detail = _redact_secrets(detail, secrets)
    if timed_out:
        return False, "git push 超时（已脱敏）" + (("\n" + detail) if detail else "")
    return rc == 0, detail


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
