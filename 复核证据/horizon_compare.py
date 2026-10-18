import os
import json, subprocess
from datetime import date, timedelta
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r=subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw":r.stdout[:300]}

rows={}
for s,e in [("2005-01-01","2014-12-31"),("2015-01-01","2024-12-31")]:
    d=call("https://open.lixinger.com/api/cn/index/fundamental",
      {"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,"metricsList":["cp"]})
    for x in d.get("data",[]):
        rows[x["date"][:10]]=x.get("cp")
dates=sorted(k for k in rows if rows[k] is not None)
cp={k:rows[k] for k in dates}
idx={d:i for i,d in enumerate(dates)}
print(f"序列: {dates[0]} ~ {dates[-1]}  共 {len(dates)} 日")

# 三种口径下"1季度"实际天数分布
import statistics
def analyze(label, pick):
    retail=[]
    for i,dt in enumerate(dates[:-5]):
        j=pick(i,dt)
        if j is None or j>=len(dates): continue
        if cp[dates[i]]<=0: continue
        retail.append((cp[dates[j]]/cp[dates[i]]-1)*100)
    if retail:
        print(f"  {label:26s} n={len(retail):5d}  均值={statistics.mean(retail):6.3f}%  中位={statistics.median(retail):6.3f}%  标准差={statistics.pstdev(retail):5.2f}")

# 63 交易日
analyze("固定 63 交易日", lambda i,dt: i+63)
# 61 交易日
analyze("固定 61 交易日", lambda i,dt: i+61)
# 60 交易日
analyze("固定 60 交易日", lambda i,dt: i+60)

# 自然月跳 +3 月
from datetime import datetime
def add_months(dstr, n):
    y,m,dd=map(int,dstr.split("-"))
    m2=m+n; y2=y+(m2-1)//12; m2=(m2-1)%12+1
    # 顺延到下一个交易日
    target=date(y2,m2,min(dd,28))
    for k in range(0,15):
        cand=(target+timedelta(days=k)).isoformat()
        if cand in idx: return idx[cand]
    return None
analyze("自然月 +3 月(顺延)", lambda i,dt: add_months(dt,3))

# 关键对比：63 vs 61 的持有期实际跨度
print("\n=== 63 vs 61 vs 60 的实际年化跨度 ===")
print(f"  63 交易日 = 63/242.95 = {63/242.95:.4f} 年 = {63/242.95*12:.2f} 个月")
print(f"  61 交易日 = 61/242.95 = {61/242.95:.4f} 年 = {61/242.95*12:.2f} 个月")
print(f"  60 交易日 = 60/242.95 = {60/242.95:.4f} 年 = {60/242.95*12:.2f} 个月")
print(f"  实际 3 自然月 = 0.25 年 = {0.25*242.95:.2f} 交易日")
print(f"\n  → 最接近'3个月'的是 61 交易日（60.74天）")
