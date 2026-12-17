#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""方案文档发布闸门（release gate）

一条命令完成：检查 → 构建 → 同步网盘 → 远程核对 → 写状态。

用法：
  python3 sync.py              # 完整发布（检查 + 构建 + 上传 + 核对）
  python3 sync.py --check      # 只做检查，不构建不上传
  python3 sync.py --dry-run    # 检查 + 构建，不上传

退出码：
  0  全部通过
  1  检查未通过（不构建、不上传）
  2  构建失败
  3  上传失败（网盘保持原样，不会被污染）
  4  **落库核对不一致**（PUT 成功但网盘上的字节数对不上，见 verify_remote.py）

上传凭证：脚本本身不含任何票据。
调用方先调 tdrive.file_upload 拿票据，存成 /tmp/_tdrive_<name>.json，
脚本读取后 PUT，再用 HTTP 200 才算成功。
"""
import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time

BASE = pathlib.Path(__file__).resolve().parent
STATE = BASE / ".sync_state.json"
TICKET_DIR = pathlib.Path("/tmp")

#: 四份交付文档所在的网盘目录（指数投资分析技能-架构方案）。
#: ⚠️ v64 第一版写的是 "QEyyVRuZZDHy"（那是**它的上一层**，放 core.py 等散件），
#:    于是核对器列了一个根本不含这四份文档的目录。
#:
#: v64 新增。起因（E80）：核对网盘落库要用 dir_list 的返回体，而这份返回体
#: 此前是**手拼**的 —— 我把根目录 11 项和某个子目录 5 项合在一起，那堆条目里
#: 恰好残留一对同名、旧尺寸的 `论证过程记录.md/.html`，核对器于是报「网盘上是旧对象」，
#: 真相却是这四份文档已经不在那个目录里了。手拼清单的人既不知道目录选得对不对，
#: 也不知道漏没漏项，所以必须让工具自己记住「该列哪个目录」。
DRIVE_DIR_ID = "QSJBnVwQCagz"

# ---------- 文件清单 ----------
DOCS = [
    {
        "md": "架构论证方案.md",
        "html": "架构论证方案.html",
        "title": "指数投资分析技能 · 架构方案",
        "sub": "架构方案",
    },
    {
        "md": "论证过程记录.md",
        "html": "论证过程记录.html",
        "title": "指数投资分析技能 · 论证过程记录",
        "sub": "论证过程记录",
    },
]

PROXY_KEYS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


# ---------- 工具 ----------
def sha(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def clean_env():
    return {k: v for k, v in os.environ.items() if k.lower() not in PROXY_KEYS}


def load_state():
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {}


def save_state(st):
    STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")


def version_of(text):
    """取正文里最先出现的『版本 N』。"""
    m = re.search(r"\*\*版本\s*(\d+)\*\*", text)
    return int(m.group(1)) if m else None


# ---------- 检查层 ----------
class Checker:
    def __init__(self):
        self.errors = []
        self.warns = []

    def err(self, msg):
        self.errors.append(msg)

    def warn(self, msg):
        self.warns.append(msg)

    # 1. 版本一致性
    def check_version(self):
        plan = (BASE / "架构论证方案.md").read_text(encoding="utf-8")
        rec = (BASE / "论证过程记录.md").read_text(encoding="utf-8")

        vp, vr = version_of(plan), version_of(rec)

        # 方案第 3 行必须就是版本行（打开即见）
        lines = plan.split("\n")
        if len(lines) < 3 or not re.match(r"^\*\*版本\s*\d+\*\*", lines[2].strip()):
            self.err("方案第 3 行不是版本行（用户要求打开即可见版本号）")

        if vp is None:
            self.err("方案正文找不到『**版本 N**』")
        if vr is None:
            self.err("记录正文找不到『版本 N』")
        if vp is not None and vr is not None and vp != vr:
            self.err(f"版本不一致：方案 v{vp}，记录 v{vr}")

        # 尾注版本必须与正文一致
        tail = re.findall(r"\*版本\s*\*\*(\d+)\*\*", plan)
        if tail and int(tail[-1]) != vp:
            self.err(f"方案尾注版本 v{tail[-1]} 与正文 v{vp} 不符")

        # 记录版本表必须覆盖到当前版本
        if vp is not None and f"| **{vp}** |" not in rec:
            self.err(f"记录版本表缺少第 {vp} 行")

        self.vp = vp
        return vp

    # 2. 结构：章节编号连续 + 交叉引用无悬空
    def check_structure(self):
        plan = (BASE / "架构论证方案.md").read_text(encoding="utf-8")

        heads = re.findall(r"^#{2,4}\s+([\d.]+)", plan, re.M)
        heads_set = set(heads)

        # 二级章节下的 3.x 必须从 1 连续
        nums = sorted({int(h.split(".")[1]) for h in heads if h.startswith("3.")})
        if nums:
            expect = list(range(1, max(nums) + 1))
            if nums != expect:
                missing = set(expect) - set(nums)
                self.err(f"第三章小节编号不连续，缺：{sorted(missing)}")

        # §x.y 引用必须指向存在的标题
        refs = set(re.findall(r"§([\d.]+)", plan))
        dangling = {r for r in refs if r.rstrip(".") not in heads_set}
        if dangling:
            self.err(f"交叉引用悬空：{sorted(dangling)}")

        # E 台账 / Q 清单：引用不悬空
        e_def = set(re.findall(r"^\|\s*\*{0,2}(E\d+)\*{0,2}\s*\|", plan, re.M))
        e_ref = set(re.findall(r"\bE(\d{1,2})\b", plan))
        # 只校验带字母 E 明确写法
        e_missing = {f"E{n}" for n in e_ref if f"E{n}" not in e_def and int(n) <= 60}
        if e_missing:
            self.warn(f"疑似 E 编号引用但台账无此条：{sorted(e_missing)[:8]}")

        # 乱码检测（历史上出过一次 U+FFFD）
        if "\ufffd" in plan:
            bad = [i + 1 for i, l in enumerate(plan.split("\n")) if "\ufffd" in l]
            self.err(f"正文含乱码字符 U+FFFD，行号：{bad}")

    # 3. 重复度：同一长句不得在第三章之后重复抄第一章
    def check_duplication(self):
        plan = (BASE / "架构论证方案.md").read_text(encoding="utf-8")
        lines = [l.strip() for l in plan.split("\n")]

        # 非空、非表格、非代码的正文句子，长度 > 30 才比较
        seen = {}
        for i, l in enumerate(lines):
            if len(l) < 30 or l.startswith(("|", "```", "#", ">")):
                continue
            seen.setdefault(l, []).append(i + 1)
        dup = {k: v for k, v in seen.items() if len(v) > 1}
        if dup:
            sample = list(dup.items())[:3]
            detail = "；".join(f"行{v}「{k[:24]}…」" for k, v in sample)
            self.warn(f"疑似重复正文 {len(dup)} 处：{detail}")

    # 4. 关键口径不得出现在互相矛盾的表述里
    def check_invariants(self):
        plan = (BASE / "架构论证方案.md").read_text(encoding="utf-8")

        rules = [
            # 左端必须是 cp，出现「左端用 mc」即错
            (r"左端用\s*`?mc`?", "左端应为 cp，不得用 mc"),
            # 分位公式不得写成 /n
            (r"\((?:秩|rank)\s*[-−]\s*1\)\s*/\s*n\b", "分位公式分母应为 n−1，不得为 n"),
            # 交易日窗口
            (r"100\s*个?交易日", None),
        ]
        for pat, msg in rules:
            if msg and re.search(pat, plan):
                self.err(msg)

        # 财务字段三分类（v56 重写）。
        #
        # ⚠️ v55 及以前这里是**一个 set 混装**：三个正选字段与 `np.ttm`/`toe.t`
        #    平铺在同一个 `allowed` 里。后果是 `np.ttm`（合并净利润，含少数股东损益，
        #    E29 实测差 6%）在代码里被当成「允许使用」——而 Q18 的原话是
        #    「全篇不再使用其他财务字段」。白名单放行一个已被否决的字段，
        #    等于把口径纪律的一条防线静默拆掉，且没人会去读那个 set。
        #
        #    现分三类，每类语义不同：
        primary = {
            "q.ps.npatshaoehopc.ttm",   # PE 分母（归母净利润 TTM）
            "q.bs.tetshaoehopc.t",      # PB 分母（归母净资产时点）
            "q.ps.toi.ttm",             # PS 分母（营业总收入 TTM）
        }
        # 受控例外：仅在**方案明确规定的场景**下可用，且必须标注待确认。
        # · `toe.t`：E35 实测美股 `.INX` 无 `tetshaoehopc`，只能退到权益合计
        #   （与归母差 2.6%），Q34 已写明「美股暂用 toe.t 并标待确认」。
        controlled = {
            "q.bs.toe.t": "美股无归母净资产字段时的退路（E35 / Q34，须标待确认）",
        }
        # 已否决：出现在方案里只作为**反例**（E29 对齐率 0.944，明确 ❌）。
        rejected = {
            "q.ps.np.ttm": "合并净利润，含少数股东损益，E29 实测差约 6%，Q18 禁用",
        }
        # 方案文档里**允许被提及**的字段集 = 正选 + 受控例外 + 反例。
        # 反例之所以要允许「提及」，是因为方案需要用表格记录「它为什么被否决」
        # （E29 那行写着 0.944 ❌）。文档提它是记账，代码用它才是违规。
        allowed_in_doc = set(primary) | set(controlled) | set(rejected)
        used = set(re.findall(r"`(q\.[a-z]+\.[a-z_]+(?:\.[a-z_]+)?)`", plan))
        extra = {u for u in used if u not in allowed_in_doc}
        if extra:
            self.warn(f"出现清单外的财务字段：{sorted(extra)}")

        # 硬拦截：已否决字段不得出现在**代码**里（方案正文提它是为了记录反例，不算）
        code_hits = []
        for py in ("config.py", "contracts.py", "data_source.py",
                   "stats/fundamentals.py", "stats/attribution.py"):
            fp = BASE / py
            if not fp.is_file():
                continue
            src = fp.read_text(encoding="utf-8")
            for fld in rejected:
                # 允许出现在注释里（解释为什么不用），只拦真实取数写法
                for m in re.finditer(re.escape(fld), src):
                    line = src[:m.start()].rsplit("\n", 1)[-1]
                    if not line.lstrip().startswith("#"):
                        code_hits.append(f"{py}: {fld}")
        if code_hits:
            self.err(f"代码中使用了已否决的财务字段：{sorted(set(code_hits))}")

    # 5. 记录完整性：版本表每行都要有内容
    def check_record(self):
        rec = (BASE / "论证过程记录.md").read_text(encoding="utf-8")
        bad = []
        for line in rec.split("\n"):
            if re.match(r"^\|\s*\*\*\d+\*\*\s*\|", line):
                cells = [c.strip() for c in line.strip("|").split("|")]
                if len(cells) < 3 or not cells[-1] or cells[-1] in ("—", "-"):
                    bad.append(line[:30])
        if bad:
            self.warn(f"记录版本表有 {len(bad)} 行说明为空：{bad[:3]}")

    # 6. HTML 与 MD 同步：HTML 里必须含 md 的版本号
    def check_html_fresh(self):
        for d in DOCS:
            md, html = BASE / d["md"], BASE / d["html"]
            if not html.exists():
                self.warn(f"{d['html']} 不存在，将重新构建")
                continue
            v = version_of(md.read_text(encoding="utf-8"))
            h = html.read_text(encoding="utf-8")
            if v is not None and f"v{v}" not in h:
                self.warn(f"{d['html']} 未包含当前版本 v{v}，需重建")
            if md.stat().st_mtime > html.stat().st_mtime:
                self.warn(f"{d['html']} 比 {d['md']} 旧，需重建")

    def run(self):
        self.check_version()
        self.check_structure()
        self.check_duplication()
        self.check_invariants()
        self.check_record()
        self.check_html_fresh()
        return self.errors, self.warns


# ---------- 构建层 ----------
def build():
    for d in DOCS:
        md = BASE / d["md"]
        if not md.exists():
            print(f"  跳过（不存在）：{d['md']}")
            continue
        v = version_of(md.read_text(encoding="utf-8"))
        sub = f"{d['sub']} v{v}" if v else d["sub"]
        r = subprocess.run(
            [sys.executable, str(BASE / "build_html.py"), d["md"], d["html"], d["title"], sub],
            cwd=BASE, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        print("  " + (r.stdout.strip() or r.stderr.strip()))
        if r.returncode != 0:
            return False
    return True


# ---------- 上传层 ----------
def upload_one(local: pathlib.Path, ticket: dict, remote_name: str):
    """PUT + 校验 HTTP 200 + 校验大小。返回 (ok, msg)。"""
    url = "https://" + ticket["domain"] + ticket["path"]
    headers = ticket["headers"]

    # 签名声明的头必须齐发
    auth = headers.get("Authorization", "")
    declared = []
    for part in auth.split("&"):
        if part.startswith("q-header-list="):
            declared = [h for h in part.split("=", 1)[1].split(";") if h]

    cmd = ["curl", "-sS", "-X", "PUT", "-o", "/tmp/_sync_resp.txt", "-w", "%{http_code}"]
    for h in declared:
        if h == "host":
            continue
        real = next((k for k in headers if k.lower() == h.lower()), None)
        if real is None:
            return False, f"签名声明的头 {h} 缺失，拒绝上传（必 SignatureDoesNotMatch）"
        cmd += ["-H", f"{real}: {headers[real]}"]
    for k, v in headers.items():
        if k not in declared:
            cmd += ["-H", f"{k}: {v}"]

    cmd += ["-T", str(local), url]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=clean_env())
    code = (r.stdout or "").strip().split("\n")[-1]

    if code != "200":
        body = pathlib.Path("/tmp/_sync_resp.txt").read_text(encoding="utf-8", errors="replace")[:300]
        return False, f"HTTP {code} {body}"

    size = local.stat().st_size
    if str(ticket.get("expected_size", size)) != str(size):
        return False, f"大小不符：本地 {size}，票据 {ticket.get('expected_size')}"
    return True, "HTTP 200"


def do_upload(dry=False):
    """按 DOCS 顺序上传，票据从 /tmp/_tdrive_<slug>.json 读取。"""
    if dry:
        print("  dry-run，跳过上传")
        return True

    ok_all = True
    results = {}
    for d in DOCS:
        for ext in ("md", "html"):
            local = BASE / d[ext]
            slug = f"{Path_stem(d[ext])}_{ext}"
            ticket_path = TICKET_DIR / f"_tdrive_{slug}.json"
            if not ticket_path.exists():
                print(f"  ✗ {d[ext]}：缺票据 {ticket_path.name}，需先调用 file_upload")
                ok_all = False
                continue
            ticket = json.loads(ticket_path.read_text(encoding="utf-8"))
            # v71：PUT 的目标名要用票据里的 `remote_name`（真实对象名），
            # 不是本地文件名 —— 换名发布（_v71r/_v71f）时两者不同，
            # 用本地名只影响日志可读性，但会让「这条日志说的是哪个对象」含糊。
            rname = ticket.get("remote_name") or d[ext]
            ok, msg = upload_one(local, ticket, rname)
            if not ok:
                print(f"  ✗ {d[ext]}：{msg}")
                ok_all = False
            else:
                print(f"  ✓ {d[ext]}：{msg}，{local.stat().st_size} 字节，待 confirm_key={ticket['confirm_key'][:12]}…")
                results[d[ext]] = {
                    "file_id": ticket.get("file_id", ""),
                    "confirm_key": ticket["confirm_key"],
                    "task_id": ticket["task_id"],
                    "size": local.stat().st_size,
                    "sha256": sha(local),
                    "file_name": ticket.get("remote_name") or ticket.get("file_name", d[ext]),
                }
    if ok_all:
        st = load_state()
        st.setdefault("pending_confirm", {}).update(results)
        st["last_upload_at"] = int(time.time())
        save_state(st)
    return ok_all


def Path_stem(name):
    return pathlib.Path(name).stem


# ---------- 主流程 ----------
def main():
    # M-17/M-20：入口把 stdout/stderr 切到 UTF-8，裸 Windows/GBK 管道下
    # 打印 ✓/⚠️/中文不再 UnicodeEncodeError（与其它入口同一约定）。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查")
    ap.add_argument("--dry-run", action="store_true", help="检查+构建，不上传")
    ap.add_argument(
        "--already-uploaded", action="store_true",
        help="四份文档已由外部上传并 confirm，只做核对不做上传（v52）。"
             "用于「先传后核」的分步发布：网盘状态由 dir_list 证明，不是靠信任")
    args = ap.parse_args()

    print("=" * 60)
    print("1/4 检查")
    print("=" * 60)
    c = Checker()
    errors, warns = c.run()
    for w in warns:
        print(f"  ⚠️  {w}")
    for e in errors:
        print(f"  ❌ {e}")
    if errors:
        print(f"\n检查未通过（{len(errors)} 项错误 / {len(warns)} 项提示），中止。")
        return 1
    print(f"  检查通过（{len(warns)} 项提示）")

    if args.check:
        return 0

    print("\n" + "=" * 60)
    print("2/4 构建 HTML")
    print("=" * 60)
    if not build():
        print("构建失败，中止。")
        return 2

    print("\n" + "=" * 60)
    print("3/5 上传网盘")
    print("=" * 60)
    if args.already_uploaded:
        # 跳过上传，但**不跳过核对**——这正是与「直接返回 True」的区别：
        # 网盘上到底是不是这一份，仍然只由下面的 dir_list 核对说了算。
        # 一条票据只能 PUT 一次（E43），所以「先传后核」是合法且必要的分步方式：
        # 第 1 步取票上传并 confirm，第 2 步（本分支）只核对。
        print("  --already-uploaded：跳过上传，只做落库核对（网盘状态由 dir_list 证明）")
    elif not do_upload(dry=args.dry_run):
        print("\n上传未全部成功，网盘保持原样，请检查票据后重试。")
        return 3

    print("\n" + "=" * 60)
    print("4/5 待确认（file_upload_complete）")
    print("=" * 60)
    if args.dry_run:
        # v52：dry-run 没上传，这里列出来的全是**上一次**留下的旧票据。
        # 把它们一条条印出来，读的人会以为「这些是这次要 confirm 的」，
        # 顺手照着去 confirm，就把旧内容落进新版本号里了。
        print("  （dry-run 没有上传，无待确认项）")
    elif args.already_uploaded:
        print("  （--already-uploaded：confirm 已在外部完成，此处无待确认项）")
    else:
        st = load_state().get("pending_confirm", {})
        for name, info in st.items():
            print(f"  - {info['file_name']}  confirm_key={info['confirm_key']}")
        print("  ⚠️ confirm 用了旧 file_id 会复用旧对象，落库尺寸不更新（v49 踩过）。")
        # v60：说清「任务状态不合法」是什么意思。
        #
        # 一张票据只对应一个上传任务，任务被 confirm 掉之后就没了。此时再拿
        # 同一张票据 confirm，服务端回 `11607 任务状态不合法`——**这不是失败**，
        # 而是「这一份早就落库了」。v59 末尾我按字面把它读成失败，
        # 差一点把已经在网盘上的四份重传一遍（重传会造出 (1) 重名文件）。
        #
        # 真正的判据始终只有一个：dir_list 里的字节数对不对。
        print("  ℹ️ 若某份 confirm 回 `11607 任务状态不合法`，意思是**该票据的上传任务已结束**——")
        print("     即这一份已经落过库，不是失败。别据此重传；以第 5 步 dir_list 核对为准。")

    # ---------------------------------------------------------------
    # 5/5 落库核对
    #
    # v49 之前这里只有一句「confirm 后用 dir_list 核对」——**一句建议**。
    # 结果就是：PUT 全部 200、终端全是 ✓、网盘上却留着一个旧对象，
    # 谁也没去核对，因为没有任何东西会因此报错。
    # 现在改成真做：只要拿到一份 dir_list 结果就逐条比字节数，
    # 不一致直接返回非零，整条发布链停下来。
    #
    # dir_list 由调用方（人或 release.py）落到 /tmp/_tdrive_list.json 再进来；
    # 没有这份文件就明确报「未核对」，**不许默认通过**。
    # ---------------------------------------------------------------
    listing = TICKET_DIR / "_tdrive_list.json"
    if args.dry_run:
        # v52：dry-run 把「上传 + confirm + 核对」全跳过了，第 5 步核对
        # 拿的是**上一次**留在这儿的 dir_list，比的是**这一次**构建出的本地文件，
        # 两者必然不等。这不是「核对失败」，是「根本没上传就核对了」。
        #
        # 必须显式说出来，不能悄悄返回 0 —— 那会让人误以为「核对过了、没问题」。
        # 这与「没有 dir_list 就报无法核对」是同一条纪律：**跳过 ≠ 通过**。
        print("\n" + "=" * 60)
        print("5/5 落库核对：**跳过**（dry-run 没有上传，无从核对）")
        print("=" * 60)
        print("  ⚠️ 这不是「通过」。要真核对，去掉 --dry-run 走完整发布。")
        return 0
    if not listing.exists():
        print("\n" + "=" * 60)
        print("5/5 落库核对：未执行（没有 dir_list 结果）")
        print("=" * 60)
        print(f"  ⋯ 未找到 {listing}")
        print("  ⚠️ 这不是「通过」，是「没核对」。传完必须拿 dir_list 结果再跑一次：")
        print("     python3 verify_remote.py --listing /tmp/_tdrive_list.json")
        # v56：这里是**唯一一处**「跳过 ≠ 通过」却返回 0 的地方。
        # 前四种「跳过」都自带合法的返回码（--check/--dry-run 走的就是这个 0）；
        # 但上传成功后拿不到 dir_list，说明核对环节压根没跑——此时返回 0，
        # 调用方看退出码就会认为发布成功，正好退回 v49「传完没人核」那个事故。
        # 所以：真的传了却没得核，一律非零；只有 dry-run 才允许跳过。
        if args.already_uploaded or not (args.dry_run or args.check):
            print("  ✗ 已经上传却没有 dir_list 结果 —— 按「核对未完成」中止（退出码 5）")
            return 5
        # 走到这里是 --check / --dry-run：根本没上传，核对无从谈起，跳过是诚实的。
        return 0

    print("\n" + "=" * 60)
    print("5/5 落库核对（以 dir_list 为准，不看 PUT 的返回值）")
    print("=" * 60)
    r = subprocess.run(
        [sys.executable, str(BASE / "verify_remote.py"), "--listing", str(listing)],
        cwd=BASE, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    out = (r.stdout or "") + (r.stderr or "")
    if out:
        print(out, end="" if out.endswith("\n") else "\n")
    return 0 if r.returncode == 0 else 4


if __name__ == "__main__":
    sys.exit(main())
