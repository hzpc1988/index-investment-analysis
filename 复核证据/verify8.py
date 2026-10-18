import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r = subprocess.run(["curl","-s","--compressed","-m","60","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:500]}

print("=== 港股 HSI fundamental ===")
U="https://open.lixinger.com/api/hk/index/fundamental"
d=call(U,{"token":T,"stockCodes":["HSI"],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","pb.mcw","ps_ttm.mcw","cp","dyr.mcw"]})
ok=d.get("code")==1 and d.get("data")
print("  ", "OK" if ok else str(d.get("error") or d.get("message"))[:120])
if ok: print("  样本:", json.dumps(d["data"][0],ensure_ascii=False)[:320])

print()
print("=== 港股 HSI fs/hybrid ===")
for fs in ["hybrid","non_financial"]:
    U2=f"https://open.lixinger.com/api/hk/index/fs/{fs}"
    d2=call(U2,{"token":T,"stockCodes":["HSI"],"startDate":"2020-01-01","endDate":"2024-12-31","metricsList":["q.ps.np.ttm","q.bs.toe.t","q.ps.oi.ttm"]})
    ok2=d2.get("code")==1 and d2.get("data")
    print(f"  hk/fs/{fs}: {'OK n='+str(len(d2['data'])) if ok2 else str(d2.get('error') or d2.get('message'))[:100]}")
    if ok2: print("     ", json.dumps(d2["data"][-1],ensure_ascii=False)[:330])

print()
print("=== 港股 r_cp ===")
d3=call(U,{"token":T,"stockCodes":["HSI"],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["r_cp"]})
print("  ", "OK" if (d3.get("code")==1 and d3.get("data")) else str(d3.get("error") or d3.get("message"))[:100])
