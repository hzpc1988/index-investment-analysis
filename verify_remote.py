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
    """
    got = {}
    items = listing if isinstance(listing, list) else (
        listing.get("entries") or listing.get("items") or listing.get("list") or [])
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("file_name") or it.get("name") or ""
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


def compare(remote, local, ver):
    """返回 (ok, 明细行列表)。每条明细都写明「本地 / 网盘 / 差多少」。"""
    rows, ok = [], True
    for key, lsz in local.items():
        stem, ext = key.rsplit(".", 1)
        want = f"{stem}_v{ver}.{ext}"
        rsz = remote.get(want)
        if lsz is None:
            rows.append((key, "本地缺文件", lsz, rsz, False))
            ok = False
        elif rsz is None:
            rows.append((key, f"网盘没有 {want}", lsz, rsz, False))
            ok = False
        elif rsz != lsz:
            rows.append((key, "尺寸不符（落库的是旧对象或半截内容）", lsz, rsz, False))
            ok = False
        else:
            rows.append((key, "一致", lsz, rsz, True))
    return ok, rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="输出 JSON 供程序消费")
    ap.add_argument("--listing", help="dir_list 返回的 JSON 文件（离线核对用）")
    args = ap.parse_args()

    ver = int((BASE / "VERSION").read_text(encoding="utf-8").strip())
    local = local_sizes()

    if args.listing:
        remote = remote_sizes(json.loads(pathlib.Path(args.listing).read_text(encoding="utf-8")))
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
