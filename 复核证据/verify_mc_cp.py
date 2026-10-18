import os
import subprocess, json, math
T = os.environ["LIXINGER_TOKEN"]
def call(s,e,m):
    r=subprocess.run(["curl","-s","--compressed","-m","60","-X","POST","https://open.lixinger.com/api/cn/index/fundamental",
      "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
      "-d",json.dumps({"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,"metricsList":m})],capture_output=True,text=True)
    try:return json.loads(r.stdout).get("data") or []
    except:return []
rows={}
for s,e in [("2016-01-01","2025-12-31")]:
    for x in call(s,e,["cp","mc","pe_ttm.mcw"]):
        rows[x["date"][:10]]=x
d=sorted(rows)
print(f"n={len(d)}  {d[0]} ~ {d[-1]}")
print(f"首日 cp/mc = {rows[d[0]]['cp']/rows[d[0]]['mc']:.6e}")
print(f"末日 cp/mc = {rows[d[-1]]['cp']/rows[d[-1]]['mc']:.6e}")
ratio0=rows[d[0]]['cp']/rows[d[0]]['mc']; ratio1=rows[d[-1]]['cp']/rows[d[-1]]['mc']
print(f"cp/mc 漂移 = {(ratio1/ratio0-1)*100:.2f}%")
