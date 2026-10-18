import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url, body):
    r = subprocess.run(["curl","-s","--compressed","-m","50","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:300]}

print("=== 验证3: 加权口径 mcw vs ew vs avg（架构专家说 ew 可通）===")
U="https://open.lixinger.com/api/cn/index/fundamental"
for m in ["pe_ttm.mcw","pe_ttm.ew","pe_ttm.ewp","pe_ttm.avg","pb.mcw","pb.ew","ps_ttm.mcw","ps_ttm.ew","dyr.mcw","dyr"]:
    d=call(U,{"token":T,"stockCode":"000300","startDate":"2024-12-01","endDate":"2024-12-31","metricsList":[m]})
    ok=d.get("code")==1 and d.get("data")
    v = d["data"][0].get(m) if ok else None
    print(f"  {m:14s} -> {'OK 值='+str(round(v,4) if isinstance(v,(int,float)) else v) if ok else 'FAIL: '+str(d.get('error',{}).get('name') or d.get('message'))[:50]}")

print()
print("=== 验证4: 港美股 fundamental / fs 可得性 ===")
for area,code in [("hk","HKHSI"),("us",".INX")]:
    U2=f"https://open.lixinger.com/api/{area}/index/fundamental"
    d=call(U2,{"token":T,"stockCodes":[code],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","pb.mcw","ps_ttm.mcw","cp","r_cp","dyr.mcw"]})
    ok=d.get("code")==1 and d.get("data")
    print(f"  {area}/fundamental {code}: {'OK' if ok else str(d.get('error') or d.get('message'))[:80]}")
    if ok: print("     样本:", json.dumps(d["data"][0],ensure_ascii=False)[:260])
