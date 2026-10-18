import os
import json, subprocess
T = os.environ["LIXINGER_TOKEN"]
def call(body):
    r = subprocess.run(["curl","-s","--compressed","-m","50","-X","POST","https://open.lixinger.com/api/cn/index/fundamental",
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:400]}
# 打印完整报错，确认参数名问题
d=call({"token":T,"stockCode":"000300","startDate":"2024-12-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw"]})
print(json.dumps(d,ensure_ascii=False)[:900])
