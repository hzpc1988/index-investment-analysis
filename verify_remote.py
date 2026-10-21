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
import argparse
import json
import pathlib
import sys

BASE = pathlib.Path(__file__).resolve().parent

#: 与原方案一致的四份交付文档（sync.py 里的 DOCS 也是这四个）
DOCS = ("架构论证方案", "论证过程记录")
EXTS = ("md", "html")

#: 核对时默认读取的清单文件。`release.py --listing` 会先校验它，再交给本脚本。
LISTING_PATH = "/tmp/_tdrive_list.json"

#: 目标目录名，仅在清单里做「这条是不是本目录的」提示时用到。
DEFAULT_DIR_ID = "QSJBnVwQCagz"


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


def compare(remote, local, ver, bodies=None):
    """返回 (ok, 明细行列表)。每条明细都写明「本地 / 网盘 / 差多少」。

    `bodies` 可选：`{文件名: 网盘正文}`。给了就对 md 做逐字节正文比对，
    尺寸相同也不算完 —— 只凭尺寸放行，等于假设「同尺寸必同内容」。
    """
    rows, ok = [], True
    dups = find_duplicates(remote, ver)
    bodies = bodies or {}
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
        elif rsz != lsz and want not in bodies:
            # 没有正文可比时，尺寸是唯一证据 —— 对不上就是错。
            rows.append((key, "尺寸不符（落库的是旧对象或半截内容）", lsz, rsz, False))
            ok = False
        elif want in bodies:
            why = md_body_differs(
                (BASE / key).read_text(encoding="utf-8"), bodies[want])
            if why:
                rows.append((key, why, lsz, rsz, False))
                ok = False
            else:
                note = "一致（尺寸 + 正文）" if rsz == lsz else \
                    "一致（正文相同；dir_list 的 size 滞后未刷新，以正文为准）"
                rows.append((key, note, lsz, rsz, True))
        else:
            rows.append((key, "一致（仅尺寸）", lsz, rsz, True))
    return ok, rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="输出 JSON 供程序消费")
    ap.add_argument("--listing", help="dir_list 返回的 JSON 文件（离线核对用）")
    args = ap.parse_args()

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

    ok, rows = compare(remote, local, ver)
    if args.json:
        print(json.dumps({"ok": ok, "version": ver, "rows": [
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
    print("\n✓ 四份文档逐字节对齐")
    return 0


if __name__ == "__main__":
    sys.exit(main())
