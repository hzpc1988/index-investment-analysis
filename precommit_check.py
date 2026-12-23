#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""提交前强制校验（git hook 的核心逻辑，可独立测试）

闸门，任一不过即非零退出，git 拒绝提交：
  ① 版本漂移：内容文件有改动但 VERSION 没升 → 拒
  ② 版本/文档/代码锁：version_lock.json 与当前树/载体/文档指纹不一致 → 拒（v395，M-18）
  ③ 自检：selfcheck.py 不过 → 拒（selfcheck 已覆盖 stats/ 全量回归）
  ④ 凭据明文：check_no_secret.py 命中 → 拒（v48 新增）
  ⑤ 版本一致：selfcheck 已覆盖（VERSION/manifest/方案/记录）
  ⑥ 绕过检测：release 类提交必须带版本号，且与 VERSION 一致

设计要点（吸取教训）：
  * 内容文件清单**不手写**，用 git ls-files 动态判定（手写名单必漏）。
  * 「内容」= 所有被跟踪文件，排除版本管理自身（VERSION / CHANGELOG / manifest / 记录表行）。
  * 不做网络请求，纯本地，秒级返回。

用法：
  python3 precommit_check.py
退出码：0 放行 / 1 拒绝
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
VERSION_FILE = BASE / "VERSION"

# 版本管理自身：改动它们不要求 bump（它们本来就是被 bump 的对象）
VERSION_ONLY = {
    "VERSION",
    "CHANGELOG.md",
    "manifest.json",
    "论证过程记录.md",
    "指数投资分析Skill方案.md",
    "指数投资分析Skill方案.html",
    "论证过程记录.html",
}

# 不参与「内容」判定的路径前缀
EXCLUDE_PREFIX = ("复核证据/", "reports/", "engine/__pycache__/")


def git(*a) -> str:
    r = subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stdout


def changed() -> list[str]:
    staged = set(git("diff", "--cached", "--name-only").split("\n"))
    unstaged = set(git("diff", "--name-only").split("\n"))
    untracked = set(git("ls-files", "--others", "--exclude-standard").split("\n"))
    return sorted(x for x in (staged | unstaged | untracked) if x.strip())


def is_content(f: str) -> bool:
    if f in VERSION_ONLY:
        return False
    if f.startswith(EXCLUDE_PREFIX):
        return False
    if f.endswith((".pyc", ".log")):
        return False
    return True


def staged_version_bumped() -> bool:
    """本次**将要提交的版本**是否高于 HEAD 的版本。

    ⚠️ v72 修一个真错：原来是 `git diff --cached -- VERSION`，
    只问「暂存区里 VERSION 有没有变」。**没 `git add` 就永远答「没变」**，
    于是明明 VERSION 已经从 71 改成 72，闸门照样喊「VERSION 未升版」。

    这不是假想：v72 实测撞到——`cat VERSION` 是 72、`git show HEAD:VERSION` 是 71、
     `git diff --cached` 是空（还没 add），闸门报「❌ 拒绝提交：两份交付文档内容有改动，
    但 VERSION 未升版」。**结论与事实相反**，而报的还是最有把握的那种口气。

    病根是「用一个间接信号（暂存区状态）去回答一个直接问题（版本号升了没）」。
    暂存区状态取决于人**什么时候** `git add`，而版本号升没升只取决于**两个数字**。
    所以改成直接比数字：工作区的 VERSION vs HEAD 的 VERSION。

    取不到 HEAD 版本（新仓库、首次提交）时返回 True —— 没有基线就不该拦。
    """
    import pathlib
    cur_raw = ""
    p = BASE / "VERSION"
    if p.is_file():
        cur_raw = p.read_text(encoding="utf-8").strip()
    head_raw = git("show", "HEAD:VERSION").strip()
    if not head_raw:
        return True                      # 没有基线：首次提交，放行
    try:
        return int(cur_raw) > int(head_raw)
    except (TypeError, ValueError):
        # 版本号不是纯数字时退回字符串比较（不许抛异常把闸门变成崩溃）
        return cur_raw != head_raw


#: 交付文档（v78 起只算 **md 源文件**）。**这是判据要看的「那一堆东西」**，不是白名单。
#:
#: v78：HTML 不再入库（509KB 重复内容，占提交体积 5%；它本来就是 md 的渲染产物，
#: 由 build_html.py 在发布时本地生成）。若继续把 HTML 放进指纹，仓库里没有它时
#: `docs_fingerprint()` 会返回 None，闸门会把任何一次提交都误判成「内容文件有改动」。
DOC_FILES = (
    "指数投资分析Skill方案.md",
    "论证过程记录.md",
)


def docs_fingerprint(files: list[str]) -> str | None:
    """交付文档（v78 起为两份 md）**当前工作区内容**的合并 sha256；读不齐就返回 None。

    为什么要这个指纹（v71）：
      第①道闸门原来只看「内容文件里有没有 .py」——只要有，就要求 VERSION 升版。
      但「改了工具」和「改了结论」是两件事：只改 `release.py` / `sync.py` /
      测试时，两份交付文档一个字节没变，网盘上那一版就是仓库里这一版，
      这个等价关系没有被破坏，**同版本重提交是安全的**（甚至更诚实：
      强行 +1 会留下一个「网盘上是空版本」的假版本）。

      而如果文档真的变了，那必须升版，否则会出现
      「VERSION 说 v71、网盘 v71 装的是上一轮内容」——正是这道闸门要拦的。

      所以判据从「改了哪些文件」换成「**文档指纹变没变**」：
      · 指纹没变 → 允许同版本（工具改动）
      · 指纹变了 → 必须升版（内容改动）

      用指纹而不是给 `.py` 开白名单，是因为白名单会漏（新增脚本就漏一个），
      而且给代码开一个笼统的口子，等于把「内容变了必须升版」也一起放松了。
      **判结果，不判过程。**

      低11：文本按 CRLF→LF 归一化后入哈希（与 version_consistency._hash_bytes /
      release_verify 的文本口径一致）。`.gitattributes` 要求 LF 入库；Windows
      工具若把工作副本写成 CRLF-only，git diff 为空却按原始字节算会假红。
    """
    import hashlib

    h = hashlib.sha256()
    for name in DOC_FILES:
        fp = BASE / name
        if not fp.is_file():
            return None
        h.update(name.encode("utf-8"))
        h.update(fp.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def recorded_fingerprint() -> str | None:
    """`manifest.json` 里记的文档指纹（上一次成功发布时的值）。"""
    import json

    fp = BASE / "manifest.json"
    if not fp.is_file():
        return None
    try:
        m = json.loads(fp.read_text(encoding="utf-8"))
    except Exception:                                          # noqa: BLE001
        return None
    v = m.get("docs_sha256")
    return v if isinstance(v, str) and v else None


def run_selfcheck() -> tuple[bool, str]:
    try:
        r = subprocess.run([sys.executable, str(BASE / "selfcheck.py")],
                           cwd=BASE, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
    except subprocess.TimeoutExpired:
        return False, "selfcheck 超时（900s），按未通过处理（可能是递归或卡死）"
    except OSError as e:
        return False, f"selfcheck 无法启动：{type(e).__name__}: {e}"
    return r.returncode == 0, (r.stdout or "") + (r.stderr or "")


def version_lock_errors() -> list[str]:
    """返回版本/文档/代码锁不一致项；空列表表示通过（v395，M-18）。

    git hook 过去只跑 selfcheck：只改工具、不改文档时允许同版本提交，却没查
    `version_lock.json`，于是「改了代码没更新锁」也能进提交。这里复用
    `version_consistency.check()`（与 ci_check.py / release.py 同一判据），
    只把它的 BASE/LOCK 临时绑定到本模块的 BASE，便于隔离副本/单测。
    """
    try:
        import version_consistency as vc
    except Exception as e:  # noqa: BLE001
        return [f"version_consistency 无法导入：{type(e).__name__}: {e}"]
    old_base, old_lock = vc.BASE, vc.LOCK
    try:
        vc.BASE = BASE
        vc.LOCK = BASE / "version_lock.json"
        ok, msgs, _info = vc.check()
        return [] if ok else (list(msgs) or ["version_lock 校验失败"])
    except Exception as e:  # noqa: BLE001
        return [f"version_lock 校验异常：{type(e).__name__}: {e}"]
    finally:
        vc.BASE, vc.LOCK = old_base, old_lock


def main() -> int:
    # v78：无 git 时**必须失败**。旧实现里 changed() 的 git 调用失败被吞，
    # 「改动 0 个文件」走了「无需检查」三态分支直接 return 0 —— 全部闸门全跳过，
    # 却能显示通过（实测可复现）。提交前校验本来就是 git hook，没有 git 就不该放行。
    try:
        probe = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"],
                               cwd=BASE, capture_output=True, text=True,
                               encoding="utf-8", errors="replace")
    except FileNotFoundError:
        probe = None
    if probe is None or probe.returncode != 0:
        print("✗ 无法运行提交前校验：本机没有可用的 git（或当前目录不是 git 仓库）。")
        print("  这是 git hook，必须先装 git。v78 起不再静默放行。")
        return 2
    files = [f for f in changed() if f]
    content = [f for f in files if is_content(f)]

    print(f"改动 {len(files)} 个文件，其中内容文件 {len(content)} 个")
    for f in content[:20]:
        print(f"  · {f}")

    # ① 版本漂移
    #
    # v71 起判据是「**两份交付文档变了没有**」，而不是「有没有 .py 改动」：
    # 只改工具时，网盘那一版仍是仓库那一版，同版本重提交是安全的；
    # 文档一变就必须升版，否则会留下「VERSION v71 / 网盘上一轮内容」的分裂。
    #
    # ⚠️ v72 修一个**报假原因**的错：原来写的是
    #     if content and cur == rec: 允许
    #     else: 拒绝，原因是「两份交付文档内容有改动」或「内容文件有改动」
    # 于是「**一个文件都没改**」这条最普通的情形掉进了 else，
    # 打印「改动 0 个文件，其中内容文件 0 个」+「❌ 拒绝提交：内容文件有改动」——
    # 同一条输出里两句话互相打脸，而它拦下的东西根本不存在。
    # 实测撞到：publish.py 的推送步骤跑它，直接报「拒绝提交」，
    # 让人以为有未提交改动，实际工作区是干净的。
    #
    # 病根是「把『无改动』当成了『有改动』的补集」——它不是，
    # 它属于**第三种状态：没什么可检查的**。三态必须分开写，不能用 if/else 硬压成两态。
    if not files:
        # M-17：无改动只意味着「跳过是否升号」——版本锁、selfcheck、凭据检查
        # 必须继续跑。native pre-push 正是在提交后干净工作树上调用本脚本：
        # 旧实现在这里 return 0，让已提交的坏锁/坏测试完全绕过兜底。
        print("ℹ️  工作区没有改动：跳过“版本升号”判断，继续执行版本锁/自检/凭据检查。")
    elif not staged_version_bumped():
        cur = docs_fingerprint(files)
        rec = recorded_fingerprint()
        if not content:
            # 改了文件，但一个内容文件都没动（例如只改了说明性文件）
            print("ℹ️  本次没有内容文件改动，允许同版本。")
        elif cur is not None and rec is not None and cur == rec:
            print("ℹ️  两份交付文档指纹与上次发布一致 —— 本次只动了工具/流程，"
                  "允许同版本重提交。")
        else:
            why = "两份交付文档内容有改动" if cur != rec else "内容文件有改动"
            print(f"\n❌ 拒绝提交：{why}，但 VERSION 未升版。")
            if rec is None:
                print("   （manifest.json 里没有 docs_sha256 记账，无法判断"
                      "「只是工具改动」——先走一次正常升版发布，把指纹记上。）")
            print("   走唯一入口：python3 release.py \"一句话说明\"")
            return 1

    # ② 版本/文档/代码锁（v395，M-18）：同版本工具改动也必须让锁对应当前文件树。
    lock_errors = version_lock_errors()
    if lock_errors:
        print("\n❌ 拒绝提交：version_lock 与当前文件树/版本载体/文档指纹不一致。")
        for msg in lock_errors:
            print("   - " + msg)
        print("   改了受控文件就要重建锁：python3 version_consistency.py --write"
              "（完整发布走 python3 release.py …）")
        return 1
    print("ℹ️  version_lock 与当前文件树/版本载体/文档指纹一致。")

    # ③ 自检
    ok, log = run_selfcheck()
    if not ok:
        print("\n❌ 拒绝提交：selfcheck 未通过。")
        print(log)
        return 1

    # ④ 凭据明文（v48 新增）
    # 为什么放在最前面而不是最后：泄漏一旦 push 出去就收不回来。
    # 这道闸门与「版本漂移」同级——都属于「发生即事故」。
    import check_no_secret
    secrets = check_no_secret.check()
    if secrets:
        print("\n❌ 拒绝提交：发现凭据明文。")
        for s in secrets:
            print("   ", s)
        print("   改成从 config.read_token() 或环境变量读；"
              "已泄漏的 token 必须去理杏仁后台作废重发。")
        return 1

    # ⑥ 绕过检测：commit message 若自称 release vN，必须与 VERSION 一致
    # 注意：COMMIT_EDITMSG 是上一次的残留，只在它是「本次」消息时才可信。
    # 判据：该文件修改时间晚于 .git/index（暂存动作）或与之同秒。
    msg_file = BASE / ".git" / "COMMIT_EDITMSG"
    idx = BASE / ".git" / "index"
    if msg_file.exists() and (not idx.exists() or msg_file.stat().st_mtime >= idx.stat().st_mtime - 1):
        msg = msg_file.read_text(encoding="utf-8", errors="replace")
        m = re.search(r"release:\s*v(\d+)", msg)
        if m:
            real = int(VERSION_FILE.read_text(encoding="utf-8").strip())
            if int(m.group(1)) != real:
                print(f"\n❌ 拒绝提交：提交信息写 v{m.group(1)}，VERSION 是 v{real}。")
                return 1

    print("\n✓ 闸门通过")
    return 0


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        # v480：config 依赖缺失（如隔离副本）时仍不能让 ✗/中文在 GBK 管道崩掉。
        for _stream in (sys.stdout, sys.stderr):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:  # noqa: BLE001
                pass
    sys.exit(main())
