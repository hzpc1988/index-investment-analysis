"""订阅探活：把「token 还能不能用」这件事变成可累积的事实。

## 为什么需要这个模块

v74 之前对「token 失效」的诊断是**错的**：代码在唯一一颗 token 401 时说
「池子太小，请再建一个」。而理杏仁开放平台的官方条款写的是：

> 如果您已经购买了理杏仁开放平台接口，**您在有效期内将不限制使用您购买的API**。
> 理杏仁开放平台独立于理杏仁用户会员。

也就是说：
  · 失效的原因是**订阅到期**（或 token 被重置），不是「次数用完」；
  · 同一账号再建一颗 token **不起作用**——到期的是订阅，两颗会一起失效。

## 为什么不能直接读到期日

实测（2026-10-22）接口返回体只有三个键：

    {"code": 1, "message": "success", "data": [...]}

**没有任何到期时间字段**。token 本身是 UUID v4（如 `a860****-6fe7-…`），
不是 JWT，所以也解不出 `exp`。结论：到期日无法从任何接口读出来。

## 那这个模块做什么

只记**能确认的事实**，不编到期日：

  1. 每次探活记一条 `日期 + 是否可用 + 指纹`，形成连续历史；
  2. 由「最后一次可用」推算两个**可计算**的量：
     · `days_since_ok` —— 已经多少天没成功了（断了多久，这个一定为真）
     · `usable_ratio`  —— 历史探活成功率（判断是不是偶发抖动）
  3. 连续失败达到阈值才告警，避免一次网络抖动就喊「过期了」。

**刻意不做的事**：不推测「还剩几天」。没有依据的倒计时比没有倒计时更坏——
用户会盯着一个编出来的日期做决策。
"""

from __future__ import annotations

import datetime as dt
import json
import pathlib

#: 探活历史文件。一行一个 JSON，追加写，便于人工 `tail` 查看。
PROBE_LOG = pathlib.Path.home() / ".lixinger_probe.jsonl"

#: 连续多少天失败才认定为「订阅很可能到期」。1 天太敏感（网络抖动/节假日维护）。
ALERT_AFTER_DAYS = 2

#: 保留多少天的历史，超过就裁剪（避免文件无限长）。
KEEP_DAYS = 400


def _today() -> str:
    return dt.date.today().isoformat()


def record(ok: bool, fingerprint: str = "", note: str = "") -> dict:
    """追加一条探活记录。同一天重复调用只保留最后一次结果（就地覆盖当天）。"""
    rec = {
        "date": _today(),
        "ok": bool(ok),
        "fp": fingerprint,
        "note": note[:200],
        "at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    rows = history()
    # 同一天同指纹：覆盖（当天多次探活以最后一次为准，避免一天几十条）
    kept = [r for r in rows
            if not (r.get("date") == rec["date"] and r.get("fp") == rec["fp"])]
    kept.append(rec)
    _write(kept)
    return rec


def _write(rows: list[dict]) -> None:
    """原子写：先写临时文件再替换，避免中断留下半行 JSON。"""
    cutoff = (dt.date.today() - dt.timedelta(days=KEEP_DAYS)).isoformat()
    rows = [r for r in rows if str(r.get("date", "")) >= cutoff]
    rows.sort(key=lambda r: (str(r.get("date", "")), str(r.get("at", ""))))
    tmp = PROBE_LOG.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                   encoding="utf-8")
    tmp.replace(PROBE_LOG)


def history() -> list[dict]:
    """读全部探活记录。文件不存在/某行损坏都跳过，不让日志问题挡住主流程。"""
    if not PROBE_LOG.is_file():
        return []
    out = []
    for line in PROBE_LOG.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:                                    # noqa: BLE001
            continue
        if isinstance(r, dict) and r.get("date"):
            out.append(r)
    return out


def verdict(fingerprint: str = "") -> dict:
    """给出当前判断。**只报告可计算的事实 + 一个明确结论**，不编到期日。

    返回字段：
      · status        healthy / stale / broken / unknown
      · days_since_ok 距最后一次成功多少天（None = 从未成功过）
      · last_ok      最后一次成功的日期
      · usable_ratio 历史探活成功率
      · advice       给人看的一句话（该做什么）
    """
    rows = history()
    if fingerprint:
        mine = [r for r in rows if r.get("fp") == fingerprint]
    else:
        mine = rows
    if not mine:
        return {
            "status": "unknown",
            "days_since_ok": None,
            "last_ok": None,
            "usable_ratio": None,
            "advice": "还没有探活记录。跑一次 `python3 probe_subscription.py` 建立基线。",
        }

    oks = [r for r in mine if r.get("ok")]
    last_ok = oks[-1]["date"] if oks else None
    if last_ok:
        days_since = (dt.date.today() - dt.date.fromisoformat(last_ok)).days
    else:
        days_since = None
    ratio = round(len(oks) / len(mine), 3)

    if not oks:
        status = "broken"
        advice = ("从未成功过：token 可能无效或是新贴错的。"
                  "去 https://www.lixinger.com/open/api 确认 token 仍在，重新复制一次。")
    elif days_since is not None and days_since >= ALERT_AFTER_DAYS:
        status = "broken"
        advice = (f"已连续 {days_since} 天取不到数。最可能是**订阅到期**——"
                  "去 https://www.lixinger.com/open/api 续费即可，"
                  "**不用再建第二个 token**（同一账号的备胎会一起失效）。")
    elif days_since == 1:
        status = "stale"
        advice = "昨天没探到成功记录，可能只是没跑或网络问题。先重跑一次确认。"
    else:
        status = "healthy"
        advice = "今天探活正常。"

    return {
        "status": status,
        "days_since_ok": days_since,
        "last_ok": last_ok,
        "usable_ratio": ratio,
        "advice": advice,
    }


def summary_line(fingerprint: str = "") -> str:
    """一行摘要，供日志/预检直接打印。"""
    v = verdict(fingerprint)
    if v["status"] == "unknown":
        return "订阅探活：暂无记录"
    tail = f"最近成功 {v['last_ok']}"
    if v["days_since_ok"] is not None:
        tail += f"（{v['days_since_ok']} 天前）"
    return f"订阅探活：{v['status']} · {tail} · 成功率 {v['usable_ratio']}"
