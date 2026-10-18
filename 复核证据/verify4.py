import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r = subprocess.run(["curl","-s","--compressed","-m","60","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:400]}

print("=== 验证3修正: 加权口径（参数名 stockCodes）===")
U="https://open.lixinger.com/api/cn/index/fundamental"
for m in ["pe_ttm.mcw","pe_ttm.ew","pe_ttm.ewp","pe_ttm.avg","pe_ttm.mcw_avg","pb.mcw","pb.ew","ps_ttm.mcw","ps_ttm.ew","dyr.mcw","dyr"]:
    d=call(U,{"token":T,"stockCodes":["000300"],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":[m]})
    ok=d.get("code")==1 and d.get("data")
    v=d["data"][0].get(m) if ok else None
    print(f"  {m:14s} -> {'OK 值='+str(round(v,4) if isinstance(v,(int,float)) else v) if ok else 'FAIL'}")

print()
print("=== 验证4修正: 港美股 fundamental + fs ===")
for area,code,fs in [("hk","HKHSI","hybrid"),("us",".INX","non_financial")]:
    U2=f"https://open.lixinger.com/api/{area}/index/fundamental"
    d=call(U2,{"token":T,"stockCodes":[code],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","pb.mcw","ps_ttm.mcw","cp","r_cp","dyr.mcw"]})
    ok=d.get("code")==1 and d.get("data")
    print(f"  {area}/fundamental {code}: {'OK' if ok else str(d.get('error') or d.get('message'))[:100]}")
    if ok: print("     ", json.dumps(d["data"][0],ensure_ascii=False)[:300])
    U3=f"https://open.lixinger.com/api/{area}/index/fs/{fs}"
    d3=call(U3,{"token":T,"stockCodes":[code],"startDate":"2020-01-01","endDate":"2024-12-31","metricsList":["q.ps.np.ttm","q.bs.toe.t","q.ps.oi.ttm"]})
    ok3=d3.get("code")==1 and d3.get("data")
    print(f"  {area}/fs/{fs} {code}: {'OK n='+str(len(d3['data'])) if ok3 else str(d3.get('error') or d3.get('message'))[:100]}")
    if ok3: print("     ", json.dumps(d3["data"][-1],ensure_ascii=False)[:300])
    print()
