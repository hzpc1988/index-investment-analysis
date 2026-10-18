# -*- coding: utf-8 -*-
"""审计专家 A1：归因 P 用 mc 还是 cp —— 独立实测
拉 cp / mc / pe_ttm.mcw / npatshaoehopc.ttm，比较 Δln(cp) 与 Δln(mc) 偏离，及两种 P 下的残差
"""
import os
import json, subprocess, math, statistics

T = os.environ["LIXINGER_TOKEN"]

def call(url, body):
    r = subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)], capture_output=True, text=True)
    try: return json.loads(r.stdout)
    except Exception: return {"raw": r.stdout[:400]}

UD = "https://open.lixinger.com/api/cn/index/fundamental"
UF = "https://open.lixinger.com/api/cn/index/fs/hybrid"

# 价格类日频：cp, mc（总市值）, pe_ttm.mcw
daily = {}
for s,e in [("2016-01-01","2019-12-31"),("2020-01-01","2024-12-31"),("2025-01-01","2025-12-31")]:
    d = call(UD, {"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,
                  "metricsList":["cp","mc","pe_ttm.mcw","pe_ttm.mcw"]})
    print(f"  [fundamental {s}~{e}] code={d.get('code')} n={len(d.get('data',[]))}")
    for x in d.get("data",[]):
        daily[x["date"][:10]] = x
print(f"日频样本: {len(daily)}  {min(daily)} ~ {max(daily)}")

dates = sorted(daily)
cp = {dt: daily[dt].get("cp") for dt in dates}
mc = {dt: daily[dt].get("mc") for dt in dates}
pe = {dt: daily[dt].get("pe_ttm.mcw") for dt in dates}

# ---- 检查 cp 与 mc 的长期偏离 ----
print("\n=== cp vs mc 长期偏离 ===")
for dt in [dates[0], dates[len(dates)//2], dates[-1]]:
    c,m,p = cp[dt], mc[dt], pe[dt]
    ratio = c/m if (c and m) else None
    print(f"  {dt}: cp={c}  mc={m}  cp/mc={ratio:.6e}  pe_ttm.mcw={p}")
if cp[dates[-1]] and mc[dates[-1]] and cp[dates[0]] and mc[dates[0]]:
    r0 = cp[dates[0]]/mc[dates[0]]; r1 = cp[dates[-1]]/mc[dates[-1]]
    print(f"  比值漂移: {r0:.4e} -> {r1:.4e}  = {(r1/r0-1)*100:.2f}%")
    print(f"  Δln(cp)={math.log(cp[dates[-1]]/cp[dates[0]]):.4f}  Δln(mc)={math.log(mc[dates[-1]]/mc[dates[0]]):.4f}")
    print(f"  两者差 = {(math.log(cp[dates[-1]]/cp[dates[0]])-math.log(mc[dates[-1]]/mc[dates[0]]))*100:.2f} pct")

# ---- 财务：归母净利润 TTM ----
print("\n=== 拉归母净利润 TTM (npatshaoehopc.ttm) ===")
fdata = {}
for s,e in [("2015-01-01","2019-12-31"),("2020-01-01","2024-12-31"),("2025-01-01","2025-12-31")]:
    d = call(UF, {"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,
                  "metricsList":["q.ps.npatshaoehopc.ttm","q.ps.np.ttm","reportDate","standardDate"]})
    print(f"  [fs {s}~{e}] code={d.get('code')} n={len(d.get('data',[]))} err={d.get('error')}")
    for x in d.get("data",[]):
        key = x.get("date","")[:10]
        fdata[key] = x
print(f"财务样本: {len(fdata)}")
if fdata:
    ks = sorted(fdata)
    print(f"  首末: {ks[0]} -> {ks[-1]}")
    print(f"  末条示例: {json.dumps(fdata[ks[-1]], ensure_ascii=False)[:300]}")

# ---- 归因残差：P 用 cp vs P 用 mc ----
print("\n=== 归因残差：ΔlnP = Δln(PE) + Δln(E)，E 用归母TTM ===")
# 构建季度财务序列（按 date=报告期）
fq = []
for k in sorted(fdata):
    np_ = fdata[k].get("q.ps.npatshaoehopc.ttm")
    if np_ is not None:
        fq.append((k, np_))
print(f"  有效归母TTM季度样本: {len(fq)}")

def e_at(dt):
    """取 <= dt 的最近一个已披露财报（用 reportDate 可见性）"""
    best = None
    for k, v in fq:
        if k <= dt:
            best = v
    return best

# 逐年计算：取每年首末交易日，比较 Δln(cp) 与 Δln(mc) 及残差
def residual(P_getter, label):
    res = []
    for y in range(2016, 2025):
        dts = [dt for dt in dates if dt[:4] == str(y)]
        if len(dts) < 2: continue
        d0, d1 = dts[0], dts[-1]
        P0, P1 = P_getter(d0), P_getter(d1)
        if not P0 or not P1 or P0 <= 0 or P1 <= 0: continue
        pe0, pe1 = pe[d0], pe[d1]
        e0, e1 = e_at(d0), e_at(d1)
        if None in (e0, e1) or e0 == 0 or e1 == 0 or e0 < 0 or e1 < 0: continue
        dlnP = math.log(P1/P0)
        dlnPE = math.log(pe1/pe0)
        dlnE = math.log(e1/e0)
        eps = dlnP - (dlnPE + dlnE)
        res.append(eps*100)
        print(f"  {label} {y}: ΔlnP={dlnP*100:7.2f}  ΔlnPE={dlnPE*100:7.2f}  ΔlnE={dlnE*100:7.2f}  残差ε={eps*100:7.2f}%")
    if res:
        print(f"  --> {label}: |ε|中位={statistics.median([abs(x) for x in res]):.2f}%  ε中位={statistics.median(res):.2f}%  范围[{min(res):.1f},{max(res):.1f}]")
    return res

rcp = residual(lambda dt: cp[dt], "P=cp")
rmc = residual(lambda dt: mc[dt], "P=mc")
