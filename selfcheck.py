#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自检（self-check）：不需要网盘票据、不需要调接口，任何人 clone 后即可跑。

检查三件事：
  1. manifest.json 结构合法、版本与方案一致
  2. stats/ 全部回归测试全绿（自动发现，含新增 test_review_*.py）
  3. 方案文档结构完整（版本行、章节编号、交叉引用）

用法：
  python3 selfcheck.py
  python3 selfcheck.py -v

退出码：0 通过 / 1 不通过
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import subprocess
import sys

BASE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

VERSION_FILE = BASE / "VERSION"


def read_version() -> int | None:
    """版本号唯一真源：仓库根目录的 VERSION 文件（纯整数，一行）。"""
    if not VERSION_FILE.exists():
        return None
    try:
        return int(VERSION_FILE.read_text(encoding="utf-8").strip())
    except ValueError:
        return None

errors: list[str] = []
warns: list[str] = []
oks: list[str] = []


def err(m):
    errors.append(m)


def warn(m):
    warns.append(m)


def ok(m):
    oks.append(m)


# ---------- 1. manifest ----------
def check_manifest():
    p = BASE / "manifest.json"
    if not p.exists():
        err("manifest.json 不存在")
        return None
    try:
        mf = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        err(f"manifest.json 不是合法 JSON：{e}")
        return None

    for k in ("project", "version", "source_of_truth", "docs", "invariants"):
        if k not in mf:
            err(f"manifest 缺字段 {k}")
    if errors:
        return mf

    # 版本三方一致：VERSION 文件（真源） / manifest / 方案正文
    vfile = read_version()
    if vfile is None:
        err("VERSION 文件缺失或不是整数")
        return mf
    plan = BASE / mf["source_of_truth"]
    if not plan.exists():
        err(f"真源文档 {mf['source_of_truth']} 不存在")
        return mf
    txt = plan.read_text(encoding="utf-8")
    mv = re.search(r"\*\*版本\s*(\d+)\*\*", txt)
    if not mv:
        err("方案正文找不到『**版本 N**』")
        return mf
    pv, mv_ = int(mv.group(1)), int(mf["version"])
    if not (vfile == pv == mv_):
        err(f"版本三方不一致：VERSION={vfile} / manifest={mv_} / 方案正文={pv}（跑 release.py 自动同步）")
    # 记录文件版本行
    rec = BASE / "论证过程记录.md"
    if rec.exists():
        rv = re.search(r"\*\*版本\s*(\d+)\*\*", rec.read_text(encoding="utf-8"))
        if rv and int(rv.group(1)) != vfile:
            err(f"论证过程记录版本 v{rv.group(1)} ≠ VERSION {vfile}")

    # docs 里列的文件都得存在
    for d in mf["docs"]:
        for ext in ("md", "html"):
            if ext in d and not (BASE / d[ext]).exists():
                warn(f"docs 声明的 {d[ext]} 不存在（构建后应生成）")

    ok(f"版本三方一致 v{vfile}（VERSION / manifest / 方案 / 记录），{len(mf['docs'])} 份文档，{len(mf['invariants'])} 条不变量")
    return mf


# ---------- 2. 统计层回归 ----------
#: v395（M-17/M-14）：自检不再只跑固定的 `stats.test_platform` 单文件。
#: 旧清单曾两次漏测：v56 的 `test_backtest` 和 v394 的 `test_review_*.py`
#: 都在 `selfcheck` 显示「全绿」时失败——「写了测试但没人跑」等于没有闸门。
#: 现在与 `ci_check.step_tests()` 同源：pytest 自动发现整个 `stats/` 目录。
#:
#: 防递归：跑 pytest 时向子进程传 `IIA_IN_SELFCHECK=1`；测试侧
#: `test_selfcheck_passes_in_clean_repo` 看到该变量就跳过，避免
#: selfcheck → pytest → selfcheck 无限循环。子进程同时显式带 UTF-8 环境变量，
#: 裸 Windows 管道下不会因 ✓/⚠️/中文输出而假红。
TEST_TARGET = "stats"
TEST_DIR = BASE / TEST_TARGET


def discover_test_files() -> list[str]:
    """列出 pytest 将在 `stats/` 自动收集的测试文件（仅文件名，排序）。"""
    names: set[str] = set()
    try:
        for pattern in ("test_*.py", "*_test.py"):
            names.update(p.name for p in TEST_DIR.glob(pattern) if p.is_file())
    except OSError:
        return []
    return sorted(names)


def _pytest_env() -> dict[str, str]:
    """给回归子进程的环境：UTF-8 stdio + 防 selfcheck 递归标记。"""
    import os

    return dict(os.environ, IIA_IN_SELFCHECK="1",
                PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def count_pytest_cases() -> int | None:
    """让 pytest 自己数一遍，拿到跨模块的真实条数。

    用 `--collect-only -q` 的最后一行（`N tests collected`）而不是自己解析
    源文件——自己数会把 parametrize、fixture 生成、skip 全算错。
    """
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q",
             TEST_TARGET],
            cwd=BASE, env=_pytest_env(), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=300)
    except Exception:                                        # noqa: BLE001
        return None
    m = re.search(r"(\d+)\s+tests?\s+collected", (r.stdout or "") + (r.stderr or ""))
    if not m:
        m = re.search(r"collected (\d+) items?", (r.stdout or "") + (r.stderr or ""))
    return int(m.group(1)) if m else None


def check_stats():
    files = discover_test_files()
    if not files:
        err(f"代码回归失败：{TEST_TARGET}/ 下未发现任何测试文件（收集 0 条）")
        return
    try:
        import pytest  # noqa: F401
    except ImportError as e:
        # M-16：缺 pytest 是门禁失败，不是可跳过的提示。pre-commit / release
        # 主门禁都依赖 selfcheck 的返回码；这里 warn+return 会让测试门禁 fail-open。
        err("未安装/无法导入 pytest：代码回归无法运行，自检按失败处理（fail-closed）。"
            " 安装：python -m pip install \"pytest>=8\"（或 -r requirements.txt）"
            f" [{type(e).__name__}: {e}]")
        return
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", TEST_TARGET, "-q",
             "-p", "no:cacheprovider", "-p", "no:tmpdir"],
            cwd=str(BASE), env=_pytest_env(), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=3000)
    except subprocess.TimeoutExpired:
        err(f"代码回归超时（{TEST_TARGET}/ 自动发现 {len(files)} 个测试文件）")
        return
    except Exception as e:  # noqa: BLE001
        err(f"代码回归无法运行（{type(e).__name__}: {e}）")
        return
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        if re.search(r"no tests ran|collected 0 items|0 tests collected", out, re.I):
            err(f"代码回归失败：{TEST_TARGET}/ 收集到 0 条测试（不可视为通过）")
            return
        ok(f"代码回归通过：{TEST_TARGET}/ 全部测试（自动发现 {len(files)} 个测试文件）")
        return
    if r.returncode == 5:
        err(f"代码回归失败：{TEST_TARGET}/ 收集到 0 条测试（pytest 退出码 5）：")
    else:
        err(f"代码回归失败（{TEST_TARGET}/ 自动发现 {len(files)} 个测试文件）：")
    for line in out.strip().splitlines()[-12:]:
        err("  " + line)


# ---------- 3. 文档结构 ----------
def check_docs():
    for name in ("指数投资分析口径规约：定义-判定-应用-验证.md", "指数投资分析Skill方案.md", "论证过程记录.md"):
        p = BASE / name
        if not p.exists():
            err(f"{name} 不存在")
            continue
        t = p.read_text(encoding="utf-8")
        if "\ufffd" in t:
            err(f"{name} 含乱码 U+FFFD")

    plan = BASE / "指数投资分析Skill方案.md"
    if not plan.exists():
        return
    t = plan.read_text(encoding="utf-8")
    lines = t.split("\n")
    # v480 方案改为「标题 → 效力/留档说明 → 版本行 → 正文」，与 release.sync_version
    # 的锚点一致：版本行必须在标题之后、第一条引用或正文二级标题之前，仍须打开即可见。
    head: list[str] = []
    for ln in lines[1:]:
        if ln.startswith(">") or ln.startswith("##"):
            break
        head.append(ln)
    if not any(re.match(r"^\*\*版本\s*\d+\*\*", ln.strip()) for ln in head):
        err("方案标题后、正文前缺少版本行")

    sec = re.findall(r"^##\s*(\d+)\.", t, re.M)
    if sec != [str(i) for i in range(1, 6)]:
        err(f"Skill方案应有连续的 1–5 节，实际 {sec}")
    domain = BASE / "指数投资分析口径规约：定义-判定-应用-验证.md"
    if domain.is_file():
        dh = re.findall(r"^##\s*(\d+)\.", domain.read_text(encoding="utf-8"), re.M)
        if dh != [str(i) for i in range(1, 16)]:
            err(f"口径规约应有连续的 15 条，实际 {len(dh)} 条")
    ok("三份主文档完整（版本行、Skill方案 5 节、业务规则 15 条）")


# ---------- 4. §六 架构完整性 ----------
#: 方案 §五 目录结构要求的文件（缺一个就报），以及每层的一句话职责
ARCH_REQUIRED = {
    "SKILL.md": "技能说明入口",
    "config.py": "① 配置层：token/限流/路由表/超时/重试",
    "contracts.py": "② 契约层：schema 校验 + 字段白名单(只暴露 reportDate) + 降级",
    "financial_fields.py": "①′ 财务原始字段按市场唯一映射（生产/独立复核共用）",
    "data_source.py": "③ 数据层：令牌桶(36/2s) + 10年分片 + 429退避 + 401降级",
    "index_universe.py": "③′ 指数清单：名称/简称/代码 → (area, code)",
    "precompute.py": "④ 预计算层：全量落 Parquet + 断点续传",
    "stats/percentile.py": "⑤ 统计层：扩张窗口分位（v313 PC估值排序）",
    "stats/tradingcal.py": "⑤ 统计层：分市场交易日历 + 自然月对齐",
    "stats/stats_hold.py": "⑤ 统计层：持有期统计（含有效样本 N、block bootstrap）",
    "stats/attribution.py": "⑤ 统计层：归因（P 用 cp）+ 除数项单列 + 残差自检",
    "stats/correlation.py": "⑤ 统计层：(3-5) 点位 vs PE/PB/PS 四频率相关性",
    "stats/fundamentals.py": "⑤ 统计层：财务分位（季频）+ 环比",
    "stats/criteria.py": "⑤ 统计层：功能二条件 3/4（当前窄窗/全低区/连续 2 季）",
    "report.py": "⑤ 报告层：单 HTML 报告",
    "run.py": "⑥ 编排层：指数名 → 全报告",
    "screen.py": "功能二：557 只批量筛选 + 四张清单/HTML",
}

#: 关键口径的实现痕迹：文件里必须出现这些字符串，否则说明口径被改掉或文件被换
ARCH_ANCHORS = {
    "contracts.py": ("visible_as_of", "reportDate", "visible_from"),
    # 清单解析必须「多义就报错」——v32 硬编码 22 条别名时「沪深」被错解成沪深300，
    # 就是因为它默认猜了。这两个痕记在，就说明降级链还在。
    "index_universe.py": ("CORE_FALLBACK", "SPOKEN_ALIASES", "无法确定是哪一个"),
    "stats/percentile.py": ("valuation_avg_rank", "valuation_key", "WINDOW", "DOMAIN"),
    "stats/stats_hold.py": ("block_bootstrap_ci", "MIN_INDEPENDENT_N"),
    "stats/attribution.py": ("RESIDUAL_ALERT", "divisor_term"),
    "stats/correlation.py": ("heuristic_autocorr_scale",),
    "stats/fundamentals.py": ("WARMUP_QUARTERS",),
    "stats/tradingcal.py": ("add_months", "TradingCalendar"),
}


def check_architecture():
    """方案 §六 是交付物的一部分。

    v24 之前这条完全靠人工对照，导致 `engine/` 与方案要求的 `stats/` 长期不一致
    而无人发现（架构专家 A1）。这里把它变成机器检查。
    """
    missing = [f for f in ARCH_REQUIRED if not (BASE / f).is_file()]
    if missing:
        err(f"§五 模块缺失 {len(missing)} 个：{', '.join(missing)}")
        return

    # 口径锚点：确认关键实现没被替换成别的东西
    bad = []
    for rel, anchors in ARCH_ANCHORS.items():
        f = BASE / rel
        txt = f.read_text(encoding="utf-8", errors="replace")
        for a in anchors:
            if a not in txt:
                bad.append(f"{rel} 缺锚点 {a!r}")
    if bad:
        for b in bad:
            err(f"口径锚点丢失：{b}")
        return

    # 旧目录不得复活
    for legacy in ("engine", "stats_test"):
        if (BASE / legacy).is_dir():
            err(f"已废弃目录 {legacy}/ 又出现了（方案 §六 要求 stats/）")
            return

    ok(f"§六 架构完整（{len(ARCH_REQUIRED)} 个模块齐备，口径锚点全部在位）")



# ---------- 3.5 凭据明文（v48） ----------
def check_secrets():
    """仓库里不许出现凭据明文。

    这条检查防的是**真实发生过**的事故：v18 把 token 明文写进
    `复核证据/verify_pb_gap.py` 并推到公开仓库。当时没有任何检查会拦，
    于是一个能用的 token 在公网上挂了 30 个版本。
    """
    try:
        import check_no_secret
    except Exception as e:  # noqa: BLE001
        err(f"check_no_secret 无法导入：{type(e).__name__} {e}")
        return
    problems = check_no_secret.check()
    if problems:
        for p in problems[:10]:
            err(f"凭据明文 {p}")
        if len(problems) > 10:
            err(f"凭据明文 另有 {len(problems) - 10} 处未列出")
    else:
        ok("无凭据明文")


def check_register():
    """注册副本必须指向**本仓库**，且版本与 VERSION 一致。

    v59 补。起因：v59 发布时发现注册副本里还写着 `version: 57`，而仓库已经是 v59——
    **而当时 selfcheck 七项全绿**。也就是说这个漂移没有任何检查会拦。

    这不是小事：注册副本是「技能被平台读到的那个入口」。它写着 v57、指向的代码却是
    v59 时，它说的那句话（"我指向单一真源"）就是假的；更糟的情形是它指向**别的目录**
    （v56 那次就是这样：注册副本指到 /root 下的一份 v55）。两种情形下
    `selfcheck` 都显示通过，因为 `selfcheck` 只看仓库自己。

    这里按三态判：
      · 注册目录不存在 → 提示（不是错误）：这是「还没装」，不是「装错了」。
      · 存在但 `.points_to` 不指向本仓库 → **错误**：技能读的不是这份代码。
      · 存在且指向本仓库，但 version 不是当前 VERSION → **错误**：路标说错了版本。

    v60 修正一处误判：**「本仓库」不是「必须等于 BASE」**。
      原来判 `str(BASE) not in text`，于是从 /tmp 下的另一份克隆里跑自检时，
      它报「注册副本没有指向 /tmp/_xxx —— 技能读的不是这份代码」。
      这句话是错的：注册副本指向 /workspace 那份，而 /workspace 和 /tmp/_xxx
      **是同一个 git 仓库的不同克隆**，谁指着谁都不是 L10a。
      L10a 的实质是「两份**不同**的代码」；同一仓库的两个克隆不是两份代码。

      改判据为：注册副本指向的那个目录，`.git` 的 origin 必须是同一个远端。
      这样：
        · 在任意克隆里跑自检都通过（只要它们同源）；
        · 指向一个**别的项目 / 已分叉的副本** 仍然报错（真正该拦的）。
    """
    home = pathlib.Path.home() / ".codebuddy" / "skills" / "index-investment-analysis"
    md = home / "SKILL.md"
    if not md.is_file():
        warn(f"注册副本不存在（{home}）——还没装过。装了才会被平台自动认出")
        return

    text = md.read_text(encoding="utf-8", errors="replace")
    cur = (BASE / "VERSION").read_text(encoding="utf-8").strip()

    # 它说它指向哪
    import re
    m = re.search(r"^version:\s*(\d+)\s*$", text, re.MULTILINE)
    said = m.group(1) if m else None
    if said != cur:
        err(f"注册副本 version={said}，而仓库是 v{cur}——路标说错了版本，"
            f"跑一次 python3 install.py 即可同步")
        return

    # 它真的指向同源仓库
    if str(BASE) in text:
        ok(f"注册副本 v{said} 指向本仓库")
        return

    # v81：没有 git 时无法判断同源，明确提示并跳过——不抛异常、也不误报错误。
    import shutil
    if shutil.which("git") is None:
        warn("本机没有 git：跳过「注册副本是否同源」校验（不影响分析与更新）")
        return

    # 不是本目录：看它指向的那个目录是不是**同一个仓库的另一份克隆**
    target = _register_target(text)
    if target is None:
        err("注册副本里找不到它指向的仓库路径（SKILL.md 说指向哪，读不出来）")
        return
    if not (target / ".git").exists():
        err(f"注册副本指向 {target}，但那里没有 .git——不是一份仓库")
        return
    mine, theirs = _origin_of(BASE), _origin_of(target)
    if not mine or not theirs:
        err(f"无法比较远端：本仓库 origin={mine!r}，注册副本 origin={theirs!r}")
        return

    def _norm(u: str) -> str:
        u = u.strip().rstrip("/")
        if u.endswith(".git"):
            u = u[:-4]
        # git@host:a/b 与 https://host/a/b 视作同一个仓库
        return re.sub(r"^git@([^:]+):", r"https://\1/", u).lower()

    if _norm(mine) == _norm(theirs):
        ok(f"注册副本 v{said} 指向同源仓库的另一份克隆（{target}）")
    else:
        err(f"注册副本指向 {target}，其远端是 {theirs}——与本仓库 {mine} 不是同一个项目（L10a 的形状）")
    return


def _register_target(text: str) -> pathlib.Path | None:
    """从 SKILL.md 正文里读出它声明的仓库路径。

    ⚠️ 第一版用 `(/[^\\s`）)]+)` 抓第一个斜杠开头的串，结果抓到的是
    `~/.codebuddy` 里的 `/code`（半截路径），后续判「那里没有 .git」——
    **报了一个完全不相干的错**。抓路径必须**先确认它是个路径**：

      ① 只认反引号里的内容（SKILL.md 的路径都写在反引号里）；
      ② 必须是 `/workspace`、`/root`、`/home`、`/tmp`、`/opt`、`/srv` 开头
         （真实仓库只会落在这几处；URL 里的 `/code` 不在此列）；
      ③ 取**出现次数最多**的那个（正文里反复引用的就是真源）。

    一个都找不到就返回 None，让调用方报「读不出来」，**不猜**。
    """
    import collections
    import re

    cand = collections.Counter()
    for m in re.finditer(r"`([^`\n]+)`", text):
        s = m.group(1).strip()
        # 只保留「看起来是绝对路径」的：以上述根开头，且不含空格
        mm = re.match(r"^(/(?:workspace|root|home|tmp|opt|srv)/[^\s]*)", s)
        if mm:
            cand[mm.group(1).rstrip("/")] += 1
    if not cand:
        return None
    # 取前两段作为仓库目录（`/workspace/指数投资分析技能/reports/` → `/workspace/指数投资分析技能`）
    best = cand.most_common(1)[0][0]
    parts = pathlib.Path(best).parts
    if len(parts) >= 3:
        best = str(pathlib.Path(*parts[:3]))
    return pathlib.Path(best)


def _origin_of(repo: pathlib.Path) -> str | None:
    """取某个 git 仓库的 origin URL；读不到返回 None（不猜）。"""
    import subprocess
    try:
        r = subprocess.run(["git", "-C", str(repo), "config", "--get", "remote.origin.url"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=15)
        return r.stdout.strip() or None
    except Exception:  # noqa: BLE001
        return None


def main():
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    mf = check_manifest()
    check_stats()
    check_docs()
    check_architecture()
    check_secrets()
    check_register()

    for x in oks:
        print(f"  ✓ {x}")
    for x in warns:
        print(f"  ⚠️  {x}")
    for x in errors:
        print(f"  ✗ {x}")

    if errors:
        print(f"\n自检未通过：{len(errors)} 项错误")
        return 1
    print(f"\n自检通过（{len(oks)} 项，{len(warns)} 项提示）")
    return 0


def _cli_entry() -> int:
    """命令行入口：任何未捕获异常都必须留下 ✗ 行再返回非零（release 预检识别）。"""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 - 崩溃也必须留下 ✗ 行，供发布门禁识别
        try:
            import config
            config.ensure_utf8_stdio()
        except Exception:  # noqa: BLE001
            pass
        import traceback
        print(f"\n✗ 自检异常终止：{type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
