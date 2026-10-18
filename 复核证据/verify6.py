import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r = subprocess.run(["curl","-s","--compressed","-m","60","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:500]}

# 去掉 r_cp，测港美股可用字段
print("=== 港美股 fundamental 可用字段（去掉 r_cp）===")
for area,code in [("hk","HKHSI"),("us",".INX")]:
    U=f"https://open.lixinger.com/api/{area}/index/fundamental"
    d=call(U,{"token":T,"stockCodes":[code],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","pb.mcw","ps_ttm.mcw","cp","dyr.mcw"]})
    ok=d.get("code")==1 and d.get("data")
    print(f"  {area} {code}: {'OK' if ok else str(d.get('error') or d.get('message'))[:110]}")
    if ok: print("     ", json.dumps(d["data"][0],ensure_ascii=False)[:320])

# 单独测 r_cp 是否对港美股无效
print()
print("=== r_cp 单独测试 ===")
for area,code in [("cn","000300"),("hk","HKHSI"),("us",".INX")]:
    U=f"https://open.lixinger.com/api/{area}/index/fundamental"
    d=call(U,{"token":T,"stockCodes":[code],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["r_cp"]})
    ok=d.get("code")==1 and d.get("data")
    print(f"  {area} r_cp: {'OK' if ok else str(d.get('error') or d.get('message'))[:100]}")

# 港股/美股 fs 各子类型测试
print()
print("=== 港股/美股 fs 子类型可用性 ===")
for area,code,code2 in [("hk","HKHSI","HSCEI"),("us",".INX",".INX")]:
    for fs in ["hybrid","non_financial","bank","security","insurance","reit","other_financial"]:
        U=f"https://open.lixinger.com/api/{area}/index/fs/{fs}"
        d=call(U,{"token":T,"stockCodes":[code],"startDate":"2020-01-01","endDate":"2024-12-31","metricsList":["q.ps.np.ttm"]})
        ok=d.get("code")==1 and d.get("data")
        print(f"  {area}/fs/{fs:15s} {code}: {'OK n='+str(len(d['data'])) if ok else str(d.get('error',{}).get('name') or d.get('message'))[:45]}")
