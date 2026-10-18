import os
import subprocess, json
T = os.environ["LIXINGER_TOKEN"]
def call(s,e):
    r=subprocess.run(["curl","-s","--compressed","-m","60","-X","POST","https://open.lixinger.com/api/cn/index/fs/hybrid",
      "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
      "-d",json.dumps({"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,
       "metricsList":["q.ps.np.ttm","q.ps.npatshaoehopc.ttm"]})],capture_output=True,text=True)
    try:return json.loads(r.stdout).get("data") or []
    except:return []
rows={}
for s,e in [("2011-01-01","2020-12-31"),("2021-01-01","2024-12-31")]:
    for x in call(s,e): rows[x["standardDate"][:10]]=x
sd=sorted(rows)
print(f"季度数: {len(sd)}  {sd[0]} ~ {sd[-1]}")
print("\n标准期        净利润TTM(亿)   归母TTM(亿)   环比(绝对值分母)")
prev=None
for k in sd:
    np_=rows[k]["q"]["ps"]["np"]["ttm"]; npc=rows[k]["q"]["ps"].get("npatshaoehopc",{}).get("ttm")
    g=""
    if prev is not None and prev!=0:
        g=f"{(np_-prev)/abs(prev)*100:8.2f}%"
    print(f"{k}  {np_/1e8 if np_ else 0:12.1f}  {npc/1e8 if npc else 0:12.1f}  {g}")
    prev=np_
