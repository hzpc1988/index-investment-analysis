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
    from data_source import _AuthFailed, _Forbidden, _NoData, _post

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
    except _Forbidden as e:
        return False, f"403 无该市场额度/权限：{e}"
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
    if not cands:
        # 单 token 环境（~/.lixinger/token.json）也要能探测；不放进池，避免污染轮换文件。
        try:
            tok = config.read_token()
            if tok:
                cands = [tok]
        except Exception:  # noqa: BLE001
            pass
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
        lines.extend(action_steps(res, reason="empty"))
        return lines
    for r in res["rows"]:
        mark = "✓" if r["ok"] else "✗"
        extra = "（已复活）" if r["revived"] else ""
        lines.append(f"  {mark} {r['fp']}…  {r['msg']}{extra}")
    # v75：这句话以前是「可用 1 / 共 1；失效立即换 不成立」——
    #   读起来像「系统有缺陷」，其实**根本不需要换**：订阅期内不限次，
    #   到期是账号层面的事，多建一颗也会一起失效。
    #   所以现在不再用「成不成立」这种措辞，改成陈述事实 + 该盯什么。
    if res["alive"] == 0:
        lines.append(f"可用 0 / 共 {res['total']}；现在跑不了真实数据")
    elif res["total"] > res["alive"]:
        lines.append(
            f"可用 {res['alive']} / 共 {res['total']}；"
            f"另有 {res['total'] - res['alive']} 颗已失效（401 时会自动跳过）")
    else:
        lines.append(f"可用 {res['alive']} / 共 {res['total']}；"
                     f"多颗 token 共用同一份订阅，失效是账号层面的事，不用备胎")
    if not res["can_rotate"]:
        # v53：这里以前只写「再建一颗」。用户明确要求——
        # **失效时要把「怎么做」说清**，而不是丢一个结论让人自己琢磨。
        lines.extend(action_steps(
            res, reason="none_alive" if res["alive"] == 0 else "only_one"))
    return lines


# ---------------------------------------------------------------- 怎么做（v53）

#: 理杏仁站点。**只给站点根地址，不编具体路径**——
#: v53 第一版我写了 `https://www.lixinger.com/user/token`，它确实返回 200，
#: 但抓回来的只是一个 7381 字节的单页应用空壳（`<title>理杏仁 - 用数据认知世界</title>`），
#: 没有任何 token 相关内容。**200 只证明路由存在，不证明那条路走对了。**
#: 按 §4.3 的纪律：证不了的事，不给用户指路，让他从「用户中心」自己进。
SITE = "https://www.lixinger.com"


def action_steps(res: dict, reason: str) -> list[str]:
    """给出**可以直接照做**的换新步骤。

    为什么单独抽成函数：`preflight.py` 也要用同一份文案。
    两处各写一份，迟早走偏，而走偏的那份用户看不见（§4.3 的一贯教训）。

    `reason` 三态，对应三种不同处境，话不能混着说：
      · `only_one`    还有一颗活，但换不了 —— 不急，但要补
      · `none_alive`  一颗都不活 —— **现在就跑不了真实数据**，必须马上补
      · `empty`       连文件都没有 —— 从零开始配
    """
    pool = token_pool.POOL
    main = token_pool.MAIN
    head = {
        "only_one": "还能跑（有 1 颗可用）。**不需要再建第二颗**——同一账号的 token "
                    "共用一份订阅，建了会一起失效。要做的是「盯住它什么时候到期」。",
        "none_alive": "⚠️ 现在一颗可用的都没有，真实取数跑不了"
                      "（仍可用 --offline / --synthetic 出报告，但数据停在缓存截止日）。",
        "empty": "⚠️ 还没有配置任何 token。",
    }[reason]

    # v75：`only_one` 的步骤整体换了方向。
    #   旧文案让人「再建一个 token」——而理杏仁官方条款是「购买后在有效期内不限次使用」，
    #   同一账号的 token 共用一份订阅，**备胎会一起失效**。按旧文案做是白跑一趟。
    #   现在给的是「怎么确认它还好、到期了去哪续」。
    if reason == "only_one":
        return [
            "",
            f"— {head}",
            "",
            "  ① 确认它现在是好的（会真的发一次请求）：",
            f"     python3 {os.path.join(BASE, 'probe_subscription.py')}",
            f"     也可直接看池子：python3 {os.path.join(BASE, 'token_probe.py')}",
            "",
            "  ② 万一哪天报 401，按这个顺序处理（别急着重贴 token）：",
            "     a. 先看订阅到期没：https://www.lixinger.com/open/api",
            "     b. 到期了就续费，续完 token **不用换**，直接能跑",
            "     c. 只有确认是 token 被重置，才需要重新复制一次：",
            f"        echo '<新 token>' > {pool} && chmod 600 {pool}",
            "",
            "  ③ 订阅期内不限调用次数，不用为「用超了」担心。",
        ]

    steps = [
        "",
        f"— {head}",
        "  按下面三步做，大约 2 分钟：",
        "",
        "  ① 打开理杏仁，登录后进「用户中心 / 个人设置」，找到 Token 一栏",
        f"     （站点：{SITE}）",
        "     点「新建 / 生成 Token」，复制那串 36 位字符。",
        "",
        "  ② 粘进来（终端里执行，单引号别丢）：",
        f"     echo '<刚复制的 token>' >> {pool}",
        f"     chmod 600 {pool}",
        "",
        "  ③ 确认已生效：",
        f"     python3 {os.path.join(BASE, 'token_probe.py')}",
        "     看到「可用 N / 共 N；失效立即换 成立」就完事。",
    ]
    if reason == "none_alive":
        steps += [
            "",
            "  说明：旧的失效 token 不用手动删——它已在死亡名单里，",
            f"  下次会排到最后再试一次（万一是我误判，它能自己复活）。名单在 {token_pool.DEAD}",
        ]
    if reason == "empty":
        steps += [
            "",
            f"  也可以只写主文件（路径 {main}），但那样只有一颗，",
            "  「失效立即换」就不成立。建议直接写池文件，一次配两颗。",
        ]
    return steps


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
    # M-17/M-20：直接执行 CLI 时把 stdout/stderr 切到 UTF-8，
    # 裸 Windows/GBK 管道打印 ✓/✗/emoji/中文不再 UnicodeEncodeError。
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    sys.exit(main())
