#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网盘落库核对：`file_upload_complete` 之后，**以 dir_list 的返回为准**核对尺寸。

为什么必须有这个脚本（v50 新增，来自一次真实事故）：

  v49 发布 `论证过程记录.html`。PUT 返回 HTTP 200、本地 76648 字节，
  `release.py` 打印「✓ HTTP 200，76648 字节」——**看着完全正常**。
  但网盘 `dir_list` 里那一格是 **76447** 字节，是上一次遗留的旧对象。

  真因：**每张 COS 上传票据只能 PUT 一次** —— 用完即废，重传必 403
  `AccessDenied`（对照实验：拿一张早已成功过的票据重传，同样 403，
  证明工具链没坏，坏的是「一票多用」这个假设）。
  这个 HTML 第一次其实已经传上去了，可我又补了一次 PUT（403），
  再调 `file_upload_complete` 时服务端**复用了旧的 file_id**，
  落库尺寸于是停在旧值。本地和网盘差了 201 字节，差的全是三处脱敏替换。

  教训一句话概括：**「PUT 成功」不等于「网盘上现在是我这份」。**
  所以核对不能看 PUT 的返回值，只能看落库后的 dir_list。

用法：
    python3 verify_remote.py            # 核对四份文档
    python3 verify_remote.py --json     # 输出 JSON（供 release.py 消费）
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent

#: 与原方案一致的四份交付文档（sync.py 里的 DOCS 也是这四个）
DOCS = ("指数投资分析Skill方案", "论证过程记录")
EXTS = ("md", "html")

#: 核对时默认读取的清单文件。`release.py --listing` 会先校验它，再交给本脚本。
LISTING_PATH = "/tmp/_tdrive_list.json"

#: 目标目录名，仅在清单里做「这条是不是本目录的」提示时用到。
DEFAULT_DIR_ID = "QSJBnVwQCagz"

#: 网盘原文的落地目录。`file_download` 必须由调用方（人或 agent）执行并把文件
#: 原样放进这里，脚本只负责「把放好的原文读出来比」。见 `load_bodies()`。
BODY_DIR = pathlib.Path("/tmp/_tdrive_bodies")

#: `load_bodies()` 上一次真实读进来的文件路径（未去重）。
#: 存在理由见 E91：`bodies` 是**文件名键**的字典，一份文件可登两个键，
#: 所以「读到几份」不能拿 `len(bodies)` 数。这里记真实路径，去重后才是份数。
_BODY_PATHS: list[pathlib.Path] = []


def local_sizes():
    out = {}
    for d in DOCS:
        for e in EXTS:
            p = BASE / f"{d}.{e}"
            out[f"{d}.{e}"] = p.stat().st_size if p.is_file() else None
    return out


def remote_sizes(listing):
    """从 dir_list 的返回里抽出 {文件名: 字节数}。

    ⚠️ 真实返回的形状是 **`name` 不含扩展名 + `ext` 单列**：

        {"name": "论证过程记录_v50", "ext": "html", "size": "76648"}

    第一版只认 `file_name`，于是拿真实 dir_list 跑出来四条全是「网盘没有」——
    **看着像核对失败，其实是解析器一个字都没读到**。这与「检查器通过≠检查器在工作」
    是同一类错，只是方向相反：解析器返回空集，永远不会误报通过，但也永远核不出东西。
    所以这里三种形状全认：`file_name` / `name.ext` / `name`+`ext`。

    另外 **按文件名匹配，不按顺序对位** —— 网盘里多一个文件就整体错位，
    错位比错值更难发现（v49 的 201 字节就是这么藏住的）。

    ⚠️ v64 起清掉目录前缀（`子目录/文件.md` → `文件.md`）。起因是一次真实误判：
    我用 `dir_list` 拉根目录（11 项，不含这四份文档），又顺手拉了子目录
    （5 项），把两边 entries 合并后喂给本函数。合并清单里**恰好**有一对
    `论证过程记录.md 138727 / 论证过程记录.html 186236` —— 与 v63 落库的旧尺寸一模一样。
    于是核对器报「尺寸不符」，即「网盘上是旧对象」。
    **真实情况是：这四份文档已经不在根目录里了（被移走了）。**
    核对器给出的病因与实际病因完全是两码事，而两条路的处置动作相反：
    一条是「重传」，一条是「找回原目录再核」。空集还能靠「网盘没有」露馅，
    **部分残留的旧条目不会** —— 这是比 E67 更隐蔽的一层。
    """
    got = {}
    items = listing if isinstance(listing, list) else (
        listing.get("entries") or listing.get("items") or listing.get("list") or [])
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("file_name") or it.get("name") or ""
        name = name.replace("\\", "/").rsplit("/", 1)[-1]
        ext = (it.get("ext") or "").lstrip(".")
        if name and ext and not name.lower().endswith("." + ext.lower()):
            name = f"{name}.{ext}"
        size = it.get("file_size") or it.get("size")
        if name and size is not None:
            try:
                got[name] = int(size)
            except (TypeError, ValueError):
                pass
    return got


def listing_is_complete(listing):
    """判断这份 dir_list 是不是「某目录的**全部**直接子项」。

    返回 (complete: bool, why: str)。

    为什么核对器必须先问这一句：`remote_sizes()` 拿到什么就核什么，
    **它无法知道自己是只拿到了第一页、拿到了合并清单、还是拿到了另一个目录**。
    清单不全时，缺的那几份会被报成「网盘没有」，看着像核对失败、其实清单错了；
    清单混了子目录时，会把子目录里的同名残片当成目标文件核对（v64 的真事故）。

    判据只认**工具返回里能自证的字段**，一个都不能少：
      · `total_num`    必须是整数且等于条目数（缺了就无法证明「没漏」）
      · `next_cursor`  必须存在且为空（缺了就无法证明「没有下一页」）
      · `dir_id`       必须存在，且 entries 里每个非空 `parent_id` 都要与之一致

    ⚠️ 第一版把缺字段当成「不知道，先放行」——那等于**自证条款豁免了自己**。
    实测代价很直接：`/tmp/_tdrive_list.json` 是我早先手抄的 4 条裸条目，
    上面三个字段一个都没有，第一版判它「完整（4 项，无下一页）」。
    一份四行手抄表就这样拿到了「已核对」的签字（E80 的第二层）。
    所以现在缺字段一律拒绝：**不能自证，就不许出结论**。
    """
    if isinstance(listing, list):
        return False, "裸列表，无 next_cursor/total_num/parent_id，无法自证完整"
    if not isinstance(listing, dict):
        return False, "返回体不是对象，无法解析"
    items = listing.get("entries") or listing.get("items") or listing.get("list")
    if items is None:
        return False, "返回体里没有 entries/items/list 字段"

    if "next_cursor" not in listing:
        return False, "缺 next_cursor 字段，无法证明没有下一页"
    if listing.get("next_cursor"):
        return False, f"还有下一页（next_cursor={listing['next_cursor']}），这份只是第一页"

    if "total_num" not in listing:
        return False, "缺 total_num 字段，无法证明没有漏项"
    try:
        total = int(listing["total_num"])
    except (TypeError, ValueError):
        return False, f"total_num 不是整数（{listing['total_num']!r}）"
    if total != len(items):
        return False, f"total_num={total} 但只拿到 {len(items)} 项，清单不全"

    want_dir = listing.get("dir_id")
    if not want_dir:
        return False, "缺 dir_id 字段，无法证明这份是本目录的清单"
    strays = [it.get("name") for it in items
              if isinstance(it, dict) and it.get("parent_id")
              and it.get("parent_id") != want_dir]
    if strays:
        shown = "、".join(str(s) for s in strays[:3])
        return False, (f"有 {len(strays)} 项不属于目录 {want_dir}（如 {shown}），"
                       "说明这份是多个目录拼起来的")
    return True, f"完整（{len(items)} 项，无下一页，total_num={total}）"


def find_duplicates(remote, ver):
    """找出同一文档在同一版本上的**重名副本**，返回 {正规名: [副本名, ...]}。

    v60 新增。起因是 v59 收尾时网盘上真的出现了
    `论证过程记录_v59.md` 与 `论证过程记录_v59 (1).md` 并存——
    `conflict_strategy=rename` 把第二次上传落了成 `(1)`。

    当时的 `compare()` 按 `_v59.md` 精确匹配，读到的是**旧那份** 111141，
    打印「尺寸不符」。结论碰巧是对的，理由却是错的：真正的问题是
    「网盘上多了一份」，不是「那份内容旧」。而如果旧那份恰好尺寸相同，
    这条检查会**直接放行**，网盘上两副本的事一个字都不会说。

    所以重名不能算「核对细节」，它是一个独立的失败条件。
    """
    dups = {}
    for name in remote:
        stem, _, ext = name.rpartition(".")
        # ⚠️ 判据是「主干里**含有** `_v59`」而不是「以它结尾」。
        #    第一版写成 `stem.endswith("_v59")`，而副本的主干是
        #    `论证过程记录_v59 (1)` —— 以 `(1)` 结尾，于是被整条漏掉，
        #    函数返回空字典，检查看着装了、其实从不触发。
        #    这与「检查项写进闸门 ≠ 检查项有效」是同一条教训的第 N 次复现。
        if f"_v{ver}" not in stem:
            continue
        head, _, tail = stem.partition(f"_v{ver}")
        if tail and not tail.strip().startswith("("):
            # `_v59` 后面还跟着别的字（不是本版本的副本命名），跳过
            continue
        base = f"{head}_v{ver}.{ext}"
        if name != base and base in remote:
            dups.setdefault(base, []).append(name)
    return dups


def md_body_differs(local_text: str, remote_text: str) -> str | None:
    """比对两份 md 正文。相同返回 None，不同返回一句人话。

    为什么要多这一步：尺寸只差 225 字节（138952 vs 138727），肉眼看着像「同一份的
    小改」。可 225 字节恰好等于 ⓐ 两三行新句 ⓑ 九个序号从 `十七` 变成 `十八` 的宽度差。
    **尺寸骗人，字节骗不了。**
    """
    if local_text == remote_text:
        return None
    ln = len(local_text.splitlines())
    rn = len(remote_text.splitlines())
    same = sum(1 for a, b in zip(local_text.splitlines(), remote_text.splitlines()) if a == b)
    return f"正文不同：本地 {ln} 行 / 网盘 {rn} 行，逐行相同处 {same} 行"


def load_bodies(body_dir=None):
    """读 `body_dir` 里由 `file_download` 下回来的网盘原文，返回 `{文件名: 正文}`。

    v66 起 md 与 html 都比。原以为 html 逐字节相同几乎不可能 —— 实测四份
    **全部逐字节相同**，因为它就是本地那份原样 PUT 上去的，没有二次渲染。
    既然能比，就没有理由只比尺寸：`dir_list` 的 `size` 在这台网盘上会长期滞后
    （E81），只靠它等于长期靠一个已知会撒谎的数字。

    为什么读不出来的文件要**主动记下来**而不是静默跳过（E83）：
    静默跳过等于让「下载失败」伪装成「没下载」，而「没下载」在 `compare()` 里
    会退回按尺寸判断 —— 于是一次下载失败会悄悄降级成一次较弱的核对，
    报告上却看不出区别。宁可留个洞，也不要一个看起来没事的洞。
    返回 `(bodies, bad)`，`bad` 是 `{文件名: 原因}`。

    ⚠️ v70（E90）：**两种键名都要登记**。
    这里原来只登记 `指数投资分析Skill方案.md`（不带版本号），而 `compare()` 查的是
    `指数投资分析Skill方案_v70.md`（带版本号，因为 `want = f"{stem}_v{ver}.{ext}"`）。
    两个函数对「文件名」的理解相反，于是**无论下载时存成哪种名字都必有一边对不上**：
    存不带版本号 → `compare` 说「缺 …_v70.md（下载丢了）」；
    存带版本号   → `load_bodies` 压根不读它，`compare` 还是说缺。

    这个 bug 的恶劣之处是**报错方向完全错**：它说「下载丢了」，
    于是人去重下三遍、换三种命名，文件一直在那儿。
    与 E88「InvalidAccessKeyId 读起来像密钥过期」同一形状 ——
    **错误信息的方向比错误信息本身重要**。
    修法：文件按任一名字存在都读进来，两个键名都放进 `bodies`；
    带版本号的名字用本地 VERSION 现算，不写死。
    """
    root = pathlib.Path(body_dir or BODY_DIR)
    try:
        ver = int((BASE / "VERSION").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        ver = None
    bodies, bad = {}, {}
    # v71（E91）：真实读进来的**文件路径**（去重后才是「几份」）。
    # 单独记账，因为 `bodies` 的键数 ≠ 文件数：E90 之后一份文件登两个键。
    # 不并进返回值 —— `(bodies, bad)` 的二元约定被十几条测试钉着。
    _BODY_PATHS.clear()
    for name in (f"{d}.{e}" for d in DOCS for e in EXTS):
        stem, ext = name.rsplit(".", 1)
        # 带版本号的名字优先（网盘对象就叫这个），退而认不带版本号的
        cand = [f"{stem}_v{ver}.{ext}", name] if ver is not None else [name]
        p = next((root / c for c in cand if (root / c).exists()), None)
        if p is None:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            for c in cand:
                bad[c] = f"下载的网盘原文读不出来（{type(exc).__name__}）：{exc}"
            continue
        for c in cand:
            bodies[c] = text
        _BODY_PATHS.append(p)
    return bodies, bad


def compare(remote, local, ver, bodies=None, bad_bodies=None, base=None):
    """返回 (ok, 明细行列表)。每条明细都写明「本地 / 网盘 / 差多少」。

    `bodies` 可选：`{文件名: 网盘正文}`。给了就对 md 做逐字节正文比对，
    尺寸相同也不算完 —— 只凭尺寸放行，等于假设「同尺寸必同内容」。

    `base` 可选：本地文件所在目录（默认本文件同目录）。给它是为了能拿临时目录做测试，
    **不是为了放宽判据** —— 判据只有「内容」和「尺寸」两条。

    ⚠️ `bodies` 是**覆盖**而非补充：一旦调用方声明「我下载了原文」，
    那么每份文件都必须在 `bodies` 里出现。缺了就是错，不许退回按尺寸判断。
    这是 E83 的形状 —— 核对器的证据来源塌了一半，而它自己不作声，
    报告仍然打印「✓ 一致（仅尺寸）」，与它没塌时长得一模一样。
    """
    rows, ok = [], True
    root = pathlib.Path(base) if base else BASE
    dups = find_duplicates(remote, ver)
    bodies = bodies or {}
    bad_bodies = bad_bodies or {}
    for key, lsz in local.items():
        stem, ext = key.rsplit(".", 1)
        want = f"{stem}_v{ver}.{ext}"
        rsz = remote.get(want)
        # ⚠️ v63 起两种命名都认：带 `_v63` 后缀的版本快照，和不带后缀的主文件。
        #    为什么要认后者：网盘发布既可能「新增一份 _v63」也可能「覆盖主文件」，
        #    v63 这次用的是 overwrite（主文件升级为最新，不留后缀），
        #    而 compare() 只认 `_v63`，于是四份明明都对却全报「网盘没有」——
        #    **核对器的判据比现实窄，就会把成功说成失败**，与 E67 同一形状。
        if rsz is None:
            plain = f"{stem}.{ext}"
            if plain in remote:
                want, rsz = plain, remote[plain]
        if lsz is None:
            rows.append((key, "本地缺文件", lsz, rsz, False))
            ok = False
        elif rsz is None:
            rows.append((key, f"网盘没有 {want}", lsz, rsz, False))
            ok = False
        elif want in dups:
            # 尺寸可能碰巧是对的，但只要存在重名副本，「网盘上是这一份」就说不清
            rows.append((key, f"网盘存在重名副本 {dups[want]}，需先清理", lsz, rsz, False))
            ok = False
        elif want in bad_bodies:
            rows.append((key, bad_bodies[want], lsz, rsz, False))
            ok = False
        elif want in bodies:
            why = md_body_differs(
                (root / key).read_text(encoding="utf-8"), bodies[want])
            if why:
                rows.append((key, why, lsz, rsz, False))
                ok = False
            else:
                note = "一致（尺寸 + 正文，逐字节）" if rsz == lsz else \
                    "一致（正文逐字节相同；dir_list 的 size 滞后未刷新，以正文为准）"
                rows.append((key, note, lsz, rsz, True))
        elif bodies:
            # 声明过「我下载了原文」，却拿不出这一份 —— 不许退回按尺寸放行。
            rows.append((key, f"缺 {BODY_DIR / want}（下载丢了），无法以正文为准", lsz, rsz, False))
            ok = False
        elif rsz != lsz:
            # 没有正文可比时，尺寸是唯一证据 —— 对不上就是错。
            rows.append((key, "尺寸不符（落库的是旧对象或半截内容）", lsz, rsz, False))
            ok = False
        else:
            rows.append((key, "一致（仅尺寸）", lsz, rsz, True))
    return ok, rows


def main() -> int:
    # M-17/M-20：入口把 stdout/stderr 切到 UTF-8，裸 Windows/GBK 管道下
    # 打印 ✗/✓/中文不再 UnicodeEncodeError（与其它入口同一约定）。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="输出 JSON 供程序消费")
    ap.add_argument("--listing", help="dir_list 返回的 JSON 文件（离线核对用）")
    ap.add_argument("--bodies", nargs="?", const=str(BODY_DIR), default=str(BODY_DIR),
                    help=f"file_download 下回来的网盘原文目录（默认 {BODY_DIR}）")
    ap.add_argument("--no-bodies", action="store_true",
                    help="不读下载目录，只按 dir_list 的 size 核对（较弱，会明说）")
    args = ap.parse_args()
    bodies_dir = None if args.no_bodies else args.bodies

    ver = int((BASE / "VERSION").read_text(encoding="utf-8").strip())
    local = local_sizes()

    if args.listing:
        listing = json.loads(pathlib.Path(args.listing).read_text(encoding="utf-8"))
        complete, why = listing_is_complete(listing)
        if not complete:
            # 清单不自证完整就**不许出结论**。含糊地报「不一致」比不报更坏：
            # 它会把人引去重传，而真问题可能是「文件压根不在这份清单对应的目录里」。
            print(f"✗ dir_list 清单不完整：{why}")
            print("  这不等于『网盘与本地不一致』，只等于『这份清单不足以判断』。")
            print("  请用 `python3 release.py listing` 重新取全量清单。")
            return 5
        remote = remote_sizes(listing)
    else:
        # 没有联网 listing 时不能假装核对过 —— 直接报「无法核对」。
        # 这正是 v49 的病根：把「没核对」当成「核对通过」。
        print("✗ 未提供 dir_list 结果，无法核对（不要把它当成通过）")
        return 4

    bodies, bad = ({}, {}) if bodies_dir is None else load_bodies(bodies_dir)
    if bodies_dir is not None and (bodies or bad):
        # ⚠️ v71（E91）：**报「读到的文件数」，不能报 `len(bodies)`**。
        #    `bodies` 是按文件名登记的字典，E90 之后同一个文件会登两个键
        #    （带版本号 / 不带版本号），一份算两份 —— 磁盘上明明 4 个文件，
        #    这里印「读到 8 份」。数字翻倍本身无害，**害在这句话的作用**：
        #    它是核对报告里唯一一句「我到底拿到了多少证据」，
        #    读到 8 份会让人以为网盘上有 8 个对象、或有 4 份没被比到。
        #    与 E88/E90 同一形状：结论没错，报出来的数错了，方向就把人带偏。
        #    判据用「有几个不同文件真的读进来了」——按真实路径去重再数。
        _distinct = len({p.resolve() for p in _BODY_PATHS})
        print(f"以正文为准：读到 {_distinct} 份下载原文（{bodies_dir}；"
              f"登记 {len(bodies)} 个文件名键）")
    elif bodies_dir is None:
        print("⚠️ 未读下载原文：本次只按 dir_list 的 size 核对（较弱）")

    ok, rows = compare(remote, local, ver, bodies=bodies, bad_bodies=bad)
    if args.json:
        print(json.dumps({"ok": ok, "version": ver,
                          "by_body": sorted(bodies), "rows": [
            {"file": k, "verdict": v, "local": l, "remote": r, "pass": p} for k, v, l, r, p in rows
        ]}, ensure_ascii=False))
        return 0 if ok else 3

    print(f"网盘落库核对（v{ver}）")
    for k, v, lsz, rsz, p in rows:
        mark = "✓" if p else "✗"
        print(f"  {mark} {k:<22} 本地 {lsz!s:>7}  网盘 {rsz!s:>7}  {v}")
    if not ok:
        print("\n✗ 网盘与本地不一致。PUT 返回 200 不代表落库成功 —— 见本文件头注释。")
        return 3
    if bodies:
        print("\n✓ 四份文档逐字节对齐（比对的是网盘原文，不是 dir_list 的 size）")
    else:
        print("\n✓ 四份文档尺寸对齐（未比正文 —— 想更强就下载原文放进 "
              f"{BODY_DIR} 再跑一次）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
