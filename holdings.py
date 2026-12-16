#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机持仓/关注管理（不改排序，只改 holdings.json）。

用法：
  python holdings.py 看持仓          # 也可：持仓 / 看持有 / 持有
  python holdings.py 关注 金融科技    # 持久化关注
  python holdings.py 取消关注 金融科技
  python holdings.py 加 金融科技      # 也可：添加 / 增加 / 加入 / 增 / +
  python holdings.py 删 金融科技      # 也可：减 / 删除 / 减少 / 剔除 / 剔
  python holdings.py list
  python holdings.py add 930986 --state held --cost 0.566 --shares 4200 --price 0.567
  python holdings.py add 159851 --state watch       # 也可用 ETF 代码，自动映射到指数
  python holdings.py remove 930986
  python holdings.py state 930986 watch
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any

BASE = pathlib.Path(__file__).resolve().parent
HOLDINGS = BASE / "holdings.json"


def load() -> list[dict[str, Any]]:
    if not HOLDINGS.is_file():
        return []
    try:
        data = json.loads(HOLDINGS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        print(f"读取 holdings.json 失败：{e}", file=sys.stderr)
        raise SystemExit(2)
    if isinstance(data, dict):
        data = data.get("holdings") or []
    if not isinstance(data, list):
        print("holdings.json 应为数组", file=sys.stderr)
        raise SystemExit(2)
    return [x for x in data if isinstance(x, dict) and x.get("code")]


def save(items: list[dict[str, Any]]) -> None:
    tmp = HOLDINGS.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(HOLDINGS)


def latest_results() -> tuple[pathlib.Path | None, list[dict[str, Any]]]:
    root = BASE / "reports_screen"
    if not root.is_dir():
        return None, []
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and len(d.name) == 8 and d.name.isdigit()),
                  key=lambda d: d.name, reverse=True)
    for d in dirs:
        f = d / "results.json"
        if not f.is_file():
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return f, [x for x in (data.get("rows") or []) if isinstance(x, dict)]
    return None, []


def resolve(target: str, rows: list[dict[str, Any]]) -> tuple[str, str, str]:
    """返回 (index_code, index_name, etf_label)。支持指数代码/名称/ETF代码。"""
    t = target.strip()
    # 指数代码/名称
    for r in rows:
        if str(r.get("code")) == t or str(r.get("name")) == t:
            return str(r["code"]), str(r.get("name") or t), ""
    # ETF 代码
    for r in rows:
        etfs = list(r.get("etfs") or [])
        if r.get("etf"):
            etfs.append(r["etf"])
        for e in etfs:
            if isinstance(e, dict) and str(e.get("code")) == t:
                return (str(r["code"]), str(r.get("name") or r["code"]),
                        str(e.get("name") or t))
    return t, t, ""


def find_index(items: list[dict[str, Any]], target: str, rows: list[dict[str, Any]]) -> str:
    for x in items:
        if str(x.get("code")) == target:
            return str(x["code"])
    code, _, _ = resolve(target, rows)
    return code


def cmd_list(_: argparse.Namespace) -> int:
    items = load()
    if not items:
        print("holdings.json 为空")
        return 0
    print(f"{'代码':<10} {'状态':<6} {'名称':<12} {'标的'}")
    for x in items:
        print(f"{str(x.get('code')):<10} {str(x.get('state') or 'held'):<6} "
              f"{str(x.get('name') or ''):<12} {str(x.get('etf') or '')}")
    print(f"\n共 {len(items)} 条；文件：{HOLDINGS}")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    items = load()
    rows = latest_results()[1]
    code, name, etf = resolve(args.target, rows)
    if args.name:
        name = args.name
    if args.etf:
        etf = args.etf
    cur = next((x for x in items if str(x.get("code")) == code), None)
    if cur is None:
        cur = {"code": code, "name": name, "etf": etf, "state": args.state or "held",
               "cost": None, "shares": None, "price": None, "price_date": None,
               "market_value": None, "pnl": None, "pnl_pct": None,
               "entry_date": None, "note": "", "review": ""}
        items.append(cur)
    cur["name"] = cur.get("name") or name
    cur["etf"] = etf or cur.get("etf") or ""
    # 已有条目默认保留原状态，避免 add 时误把 held 降成 watch；
    # 改状态请用 holdings.py state。
    cur["state"] = args.state or cur.get("state") or "held"
    for k in ("cost", "shares", "price", "price_date", "market_value", "pnl", "pnl_pct"):
        v = getattr(args, k)
        if v is not None:
            cur[k] = v
    if args.note is not None:
        cur["note"] = args.note
    if args.review is not None:
        cur["review"] = args.review
    save(items)
    print(f"已写入：{code} {cur.get('name')} · {cur.get('state')} · {cur.get('etf') or ''}")
    print("重新生成报告：python atlas.py 选基")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    items = load()
    rows = latest_results()[1]
    code = find_index(items, args.target, rows)
    keep = [x for x in items if str(x.get("code")) != code]
    if len(keep) == len(items):
        print(f"未找到：{args.target}", file=sys.stderr)
        return 1
    save(keep)
    print(f"已剔除：{code}")
    print("重新生成报告：python atlas.py 选基")
    return 0


def cmd_unwatch(args: argparse.Namespace) -> int:
    items = load()
    rows = latest_results()[1]
    code = find_index(items, args.target, rows)
    cur = next((x for x in items if str(x.get("code")) == code), None)
    if cur is None or str(cur.get("state") or "held") != "watch":
        print(f"{code} 不是关注状态，未改动")
        return 0
    save([x for x in items if str(x.get("code")) != code])
    print(f"已取消关注：{code}")
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    items = load()
    rows = latest_results()[1]
    code = find_index(items, args.target, rows)
    cur = next((x for x in items if str(x.get("code")) == code), None)
    if cur is None:
        print(f"未找到：{args.target}；先 add", file=sys.stderr)
        return 1
    cur["state"] = args.state
    save(items)
    print(f"{code} 状态改为 {args.state}")
    return 0


VIEW_ALIASES = ("看持仓", "看持有", "持仓", "持有")
ADD_ALIASES = ("添加", "增加", "加入", "加", "增", "+")
REMOVE_ALIASES = ("删除", "减少", "剔除", "删", "剔", "减")


def normalize_argv(argv: list[str]) -> list[str]:
    """把简单汉字命令翻译成 argparse 子命令。

    看持仓 / 持仓 / 看持有 / 持有 -> list
    加 / 添加 / 增加 / 加入 / 增 / + -> add
    减 / 删 / 删除 / 减少 / 剔除 / 剔 -> remove
    也支持“加金融科技”“删159851”这类无空格写法。
    """
    if not argv:
        return argv
    head = argv[0]
    rest = argv[1:]
    for a in VIEW_ALIASES:
        if head == a:
            return ["list"] + rest
    for a in ADD_ALIASES:
        if head == a:
            return ["add"] + rest
        if head.startswith(a) and len(head) > len(a):
            return ["add", head[len(a):]] + rest
    for a in REMOVE_ALIASES:
        if head == a:
            return ["remove"] + rest
        if head.startswith(a) and len(head) > len(a):
            return ["remove", head[len(a):]] + rest
    if head == "关注":
        return ["add"] + rest + ["--state", "watch"]
    if head == "取消关注":
        return ["unwatch"] + rest
    return argv


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    ap = argparse.ArgumentParser(
        description="本机持仓/关注管理；也可直接用汉字：看持仓 / 加 金融科技 / 删 金融科技")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="列出持仓/关注")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("add", help="添加或更新持仓/关注")
    p.add_argument("target", help="指数代码、指数名称或 ETF 代码")
    p.add_argument("--state", choices=["held", "watch"], default=None)
    p.add_argument("--name")
    p.add_argument("--etf")
    p.add_argument("--cost", type=float)
    p.add_argument("--shares", type=float)
    p.add_argument("--price", type=float)
    p.add_argument("--price-date")
    p.add_argument("--market-value", type=float)
    p.add_argument("--pnl", type=float)
    p.add_argument("--pnl-pct", type=float)
    p.add_argument("--note")
    p.add_argument("--review")
    p.set_defaults(func=cmd_add)
    p = sub.add_parser("remove", help="剔除持仓/关注")
    p.add_argument("target")
    p.set_defaults(func=cmd_remove)
    p = sub.add_parser("unwatch", help="取消关注（只删 watch，不删 held）")
    p.add_argument("target")
    p.set_defaults(func=cmd_unwatch)
    p = sub.add_parser("state", help="改状态 held/watch")
    p.add_argument("target")
    p.add_argument("state", choices=["held", "watch"])
    p.set_defaults(func=cmd_state)
    args = ap.parse_args(normalize_argv(argv))
    return int(args.func(args))


if __name__ == "__main__":
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
