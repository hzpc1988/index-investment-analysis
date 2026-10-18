import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r = subprocess.run(["curl","-s","--compressed","-m","60","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:500]}

# 港美股完整报错 = 字段白名单
for area,code in [("hk","HKHSI"),("us",".INX")]:
    U=f"https://open.lixinger.com/api/{area}/index/fundamental"
    d=call(U,{"token":T,"stockCodes":[code],"startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","pb.mcw","ps_ttm.mcw","cp","r_cp","dyr.mcw"]})
    print(f"=== {area}/fundamental 完整报错 ===")
    print(json.dumps(d,ensure_ascii=False)[:1200])
    print()
