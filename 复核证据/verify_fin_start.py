import os
import subprocess, json
T = os.environ["LIXINGER_TOKEN"]
def call(s,e):
    r=subprocess.run(["curl","-s","--compressed","-m","60","-X","POST","https://open.lixinger.com/api/cn/index/fs/hybrid",
      "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
      "-d",json.dumps({"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,"metricsList":["q.ps.np.ttm"]})],capture_output=True,text=True)
    try:return json.loads(r.stdout).get("data") or []
    except:return []
rows={}
for s,e in [("2000-01-01","2009-12-31"),("2010-01-01","2019-12-31"),("2020-01-01","2025-12-31")]:
    for x in call(s,e): rows[x["standardDate"][:10]]=x
sd=sorted(rows)
print(f"沪深300 财务季数: {len(sd)}   最早: {sd[0]}   最晚: {sd[-1]}")
print("前5期:", sd[:5])
print("第21期(起点):", sd[20] if len(sd)>20 else "N/A")
