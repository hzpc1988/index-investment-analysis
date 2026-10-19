#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""token 健康探测（v52，方案 §4.3 L8）。

## 为什么需要它

自动轮换（L7）解决的是「**跑的时候**刚好失效」。但失效常常发生在两次运行之间：
你隔了 20 天想跑一份报告，坐下来才发现 token 三天前就死了，
而池里第二颗也在两周前死了——这时候轮换救不了你，因为没有活的可换。

定时探测的作用是**把「发现失效」从运行时刻提前到每天**，
让你有充足的、不慌的时间去后台补一颗，而不是在要用的时候才发现。

## 它探测什么

对池里**每一颗** token 各发一次真实请求（不是看文件存不存在，D3 教训）。
一颗一次，成本可忽略（每日配额 1000 次）。

## 退出码

    0  池里至少有一颗可用
    1  池里一颗可用的都没有（**这是要人去处理的信号**）
    2  配置问题：池是空的 / 主 token 文件不存在

`--quiet` 只在异常时输出，适合挂 cron。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

import config  # noqa: E402
import token_pool  # noqa: E402


def probe_one(tok: str, code: str = "000300", area: str = "cn") -> tuple[bool, str]:
    """对一颗 token 发一次真实请求。只判定这一颗，不参与轮换。

    这里**故意绕过 DataSource**：DataSource 的 `_call` 会自动轮换，
    那样「探测 A」会变成「探测 A 顺便试了 B」，永远数不清哪颗死哪颗活。
    探测必须是一颗一颗、互不干扰的。
    """
    from data_source import _AuthFailed, _NoData, _post

    route = config.route_of(area)
    today = dt.date.today()
    body = {
        "token": tok,
        "stockCodes": [code],
        "startDate": (today - dt.timedelta(days=10)).isoformat(),
        "endDate": today.isoformat(),
        "metricsList": ["cp"],
    }
    try:
        obj = _post(route.fundamental_url, body)
        # 顺手读出配额，用来判断「这颗还能撑多久」
        return True, quota_hint(obj)
    except _AuthFailed as e:
        return False, f"401：{e}"
    except _NoData:
        return True, "鉴权通过（区间无数据）"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}：{e}"


def quota_hint(obj: dict) -> str:
    """从响应头/字段里尽力读配额。读不到就如实说读不到，**不猜**。"""
    for key in ("quota", "rateLimit", "rate_limit"):
        q = obj.get(key)
        if q:
            return f"可用（配额字段 {key}={q}）"
    return "可用"


def scan(code: str = "000300", area: str = "cn") -> dict:
    cands = token_pool.candidates()
    dead_before = token_pool.dead_set()
    rows = []
    for t in cands:
        fp = token_pool.fingerprint(t)
        ok, msg = probe_one(t, code, area)
        if ok:
            token_pool.revoke_dead(t)          # 复活：之前可能误判
            token_pool.record_success(t)
        else:
            if "401" in msg:
                token_pool.mark_dead(t)
        rows.append({
            "fp": fp,
            "ok": ok,
            "msg": msg,
            "was_dead": fp in dead_before,
            "revived": ok and fp in dead_before,
        })
    alive = [r for r in rows if r["ok"]]
    return {
        "checked_at": dt.datetime.now().isoformat(timespec="seconds"),
        "total": len(rows),
        "alive": len(alive),
        # 「失效立即换」只在 alive >= 2 时成立；只有 1 颗可用 = 随时会断
        "can_rotate": len(alive) >= 2,
        "rows": rows,
    }


def describe(res: dict) -> list[str]:
    lines = [f"探测时间 {res['checked_at']}"]
    if not res["rows"]:
        lines.append("池是空的：既没有 ~/.lixinger_token，也没有 ~/.lixinger_tokens")
        return lines
    for r in res["rows"]:
        mark = "✓" if r["ok"] else "✗"
        extra = "（已复活）" if r["revived"] else ""
        lines.append(f"  {mark} {r['fp']}…  {r['msg']}{extra}")
    lines.append(
        f"可用 {res['alive']} / 共 {res['total']}；"
        f"「失效立即换」{'成立' if res['can_rotate'] else '不成立（可用 < 2）'}")
    if not res["can_rotate"]:
        lines.append(
            f"  → 去理杏仁后台再建一颗，追加到 {token_pool.POOL}（一行一个），"
            f"这是这套机制唯一的硬前提。")
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="token 健康探测（v52）")
    ap.add_argument("--code", default="000300", help="探测用指数代码")
    ap.add_argument("--area", default="cn", help="cn / hk")
    ap.add_argument("--quiet", action="store_true", help="只在异常时输出（挂 cron 用）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    res = scan(args.code, args.area)
    ok = res["alive"] >= 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif not args.quiet or not ok:
        for ln in describe(res):
            print(ln)

    if not res["rows"]:
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
