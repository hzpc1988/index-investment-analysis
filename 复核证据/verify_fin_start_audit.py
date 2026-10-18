import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r=subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    return json.loads(r.stdout)
# 直接拉最早区间
d=call("https://open.lixinger.com/api/cn/index/fs/hybrid",
  {"token":T,"stockCodes":["000300"],"startDate":"2000-01-01","endDate":"2007-12-31","metricsList":["q.ps.np.ttm","q.bs.toe.t"]})
data=d.get("data",[])
print("2000-2007 区间返回:", len(data), "条")
for x in data[:6]:
    print("  ", x["date"][:10], "reportDate=",x.get("reportDate","")[:10], "np.ttm=",x.get("q",{}).get("ps",{}).get("np",{}).get("ttm"))
# 统计全部季度数
allq=set()
for s,e in [("2000-01-01","2009-12-31"),("2010-01-01","2019-12-31"),("2020-01-01","2025-12-31")]:
    dd=call("https://open.lixinger.com/api/cn/index/fs/hybrid",
      {"token":T,"stockCodes":["000300"],"startDate":s,"endDate":e,"metricsList":["q.ps.np.ttm"]})
    for x in dd.get("data",[]): allq.add(x["date"][:10])
ks=sorted(allq)
print("\n全部财务季度:", len(ks), "首=",ks[0],"末=",ks[-1])
print("第21季(",ks[20],") -> 财务分位最早出现年份 =", ks[20][:4])
