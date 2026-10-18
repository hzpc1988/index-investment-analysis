import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r = subprocess.run(["curl","-s","--compressed","-m","60","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:500]}

# 港股指数代码探测
print("=== 港股指数清单（真实 stockCode）===")
d=call("https://open.lixinger.com/api/hk/index",{"token":T})
for x in d.get("data",[])[:40]:
    print(f"  {x['stockCode']:12s} {x['name']:22s} fs={x.get('fsTableType')}")
