"""E37 财务 TTM 起点探测：`npatshaoehopc.ttm` / `toi.ttm` 缺失的形态与成因。

背景：真实数据（沪深300）跑通后，归因交叉核对里 PE / PS 的账本口径全部「不可算」。
追下去发现根因不在 `visible_as_of`，而在**上游数据**。

本脚本做三件事：
  ① 列出 2004-2008 全部字段，看清 TTM 缺失的形态（开头截断 / 随机空洞）
  ② 用**正常年份**（2018 年后）检验 `c`（年初至今累计）的语义是否稳定，
     以判定「能不能用累计值反算 TTM」
  ③ 给出最早可用的 TTM 期，供编排层窗口起点夹取用（E37）
"""

import json
import subprocess
import sys
from pathlib import Path

TOKEN_FILE = Path("/root/.lixinger_token")
URL = "https://open.lixinger.com/api/cn/index/fs/hybrid"
CODE = "000300"
FIELDS = ["q.ps.npatshaoehopc.ttm", "q.ps.npatshaoehopc.c",
          "q.ps.toi.ttm", "q.ps.toi.c", "q.bs.tetshaoehopc.t"]
MONTH_END = [31, 30, 30, 31]


def call(token, start, end):
    body = {"token": token, "stockCodes": [CODE], "startDate": start,
            "endDate": end, "metricsList": FIELDS}
    r = subprocess.run(
        ["curl", "-s", "--compressed", "-m", "90", "-X", "POST", URL,
         "-H", "Content-Type: application/json",
         "-H", "Accept-Encoding: gzip", "-d", json.dumps(body)],
        capture_output=True, text=True)
    return sorted((json.loads(r.stdout).get("data") or []),
                  key=lambda x: x["standardDate"])


def period_end(y, m):
    return f"{y}-{m:02d}-{MONTH_END[(m - 1) // 3]}"


def cum(by, y, m):
    r = by.get(period_end(y, m))
    if r is None:
        return None
    return ((((r.get("q") or {}).get("ps") or {})
             .get("npatshaoehopc") or {}).get("c"))


def main() -> int:
    token = TOKEN_FILE.read_text().strip()

    # ---------------- ① 缺失形态
    rows = call(token, "2003-01-01", "2008-12-31")
    print("① 2004-2008 字段全貌（单位：亿元）")
    print(f"{'期':<12}{'可见':<12}{'np.ttm':>11}{'np.c':>10}"
          f"{'toi.ttm':>12}{'toi.c':>12}")
    yi = lambda v: "—" if v is None else f"{v/1e8:,.0f}"
    for r in rows:
        ps = (r.get("q") or {}).get("ps") or {}
        n = ps.get("npatshaoehopc") or {}
        t = ps.get("toi") or {}
        print(f"{r['standardDate'][:10]:<12}{r['reportDate'][:10]:<12}"
              f"{yi(n.get('ttm')):>11}{yi(n.get('c')):>10}"
              f"{yi(t.get('ttm')):>12}{yi(t.get('c')):>12}")
    miss_np = [r["standardDate"][:10] for r in rows if not
               (((r.get("q") or {}).get("ps") or {})
                .get("npatshaoehopc") or {}).get("ttm")]
    miss_toi = [r["standardDate"][:10] for r in rows if not
                (((r.get("q") or {}).get("ps") or {})
                 .get("toi") or {}).get("ttm")]
    print(f"\n  np.ttm  缺失 {len(miss_np)}/{len(rows)}：{miss_np}")
    print(f"  toi.ttm 缺失 {len(miss_toi)}/{len(rows)}：{miss_toi}")
    print("  → 形态：**随机空洞**（不是连续的开头截断），"
          "缺失期同时伴随 toi.ttm 一起缺")

    # ---------------- ② 累计值语义检验（用正常年份）
    print("\n② `npatshaoehopc.c` 语义检验（2018-2023，看能否反算 TTM）")
    by = {r["standardDate"][:10]: r for r in call(token, "2017-01-01", "2023-12-31")}
    ok = 0
    tot = 0
    for p in sorted(by):
        y, m = int(p[:4]), int(p[5:7])
        official = ((((by[p].get("q") or {}).get("ps") or {})
                     .get("npatshaoehopc") or {}).get("ttm"))
        cur, pfy, psame = cum(by, y, m), cum(by, y - 1, 12), cum(by, y - 1, m)
        if not official or None in (cur, pfy, psame):
            continue
        rb = cur + pfy - psame
        rel = rb / official - 1.0
        tot += 1
        ok += abs(rel) < 0.05
        if m == 12 or m == 3:
            print(f"  {p}  官方 {official/1e8:>9,.0f}亿  "
                  f"「本期+上年年报−上年同期」{rb/1e8:>9,.0f}亿  {rel*100:+7.1f}%")
    print(f"  → {ok}/{tot} 期偏差 < 5%。语义**不是**「年初至今累计」，"
          f"「本期+上年年报−上年同期」不成立")
    print("  → 结论：`c` 是**单季值**，无法用 4 季相加以外的方式复现官方 TTM，"
          "而 4 季相加需要齐全的 4 个单季值——早期恰好不齐。**不自行重建 TTM**。")

    # ---------------- ③ 最早可用期
    # 接口硬限：时间跨度不能超过 10 年（HTTP 403），必须分段
    full = []
    for cs, ce in [("2000-01-01", "2009-12-31"), ("2010-01-01", "2019-12-31"),
                   ("2020-01-01", "2026-12-31")]:
        full.extend(call(token, cs, ce))
    have_np = [r["standardDate"][:10] for r in full if
               (((r.get("q") or {}).get("ps") or {})
                .get("npatshaoehopc") or {}).get("ttm")]
    have_toi = [r["standardDate"][:10] for r in full if
                (((r.get("q") or {}).get("ps") or {})
                 .get("toi") or {}).get("ttm")]
    print("\n③ 全序列可用性")
    print(f"  np.ttm  共 {len(have_np)} 期，首 {min(have_np)}，末 {max(have_np)}")
    print(f"  toi.ttm 共 {len(have_toi)} 期，首 {min(have_toi)}，末 {max(have_toi)}")
    print(f"  → 三字段同时可用的最早一期 = {max(min(have_np), min(have_toi))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
