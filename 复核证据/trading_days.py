import os
import json, subprocess
from collections import Counter
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r=subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw":r.stdout[:300]}

rows=set()
for s,e in [("2005-01-01","2014-12-31"),("2015-01-01","2024-12-31"),("2025-01-01","2025-12-31")]:
    d=call("https://open.lixinger.com/api/cn/index/fundamental",
      {"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,"metricsList":["cp"]})
    for x in d.get("data",[]):
        if x.get("cp") is not None:
            rows.add(x["date"][:10])

dates=sorted(rows)
print(f"沪深300 有行情交易日总数: {len(dates)}  ({dates[0]} ~ {dates[-1]})")

# 按年统计交易日数
by_year=Counter(d[:4] for d in dates)
print("\n=== 历年交易日天数 ===")
vals=[]
for y in sorted(by_year):
    v=by_year[y]
    if y not in ("2005","2025"): vals.append(v)
    print(f"  {y}: {v} 天")
print(f"\n完整年份(2006-2024) 共 {len(vals)} 年")
print(f"  平均: {sum(vals)/len(vals):.2f} 天/年")
print(f"  中位数: {sorted(vals)[len(vals)//2]} 天/年")
print(f"  最小: {min(vals)} ({sorted(by_year,key=lambda y:by_year[y])[0]})")
print(f"  最大: {max(vals)}")
print(f"  单季平均: {sum(vals)/len(vals)/4:.2f} 天")
print(f"  单季中位: {sorted(vals)[len(vals)//2]/4:.2f} 天")
