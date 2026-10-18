import os
import json, urllib.request, gzip
TOKEN = os.environ["LIXINGER_TOKEN"]
url="https://open.lixinger.com/api/cn/index/fs/hybrid"
payload={"token":TOKEN,"startDate":"2014-01-01","endDate":"2026-10-15",
         "stockCodes":["000300"],"metricsList":["q.ps.np.ttm"]}
req=urllib.request.Request(url,data=json.dumps(payload).encode(),
  headers={"Content-Type":"application/json","Accept-Encoding":"gzip","User-Agent":"Mozilla/5.0"})
resp=urllib.request.urlopen(req,timeout=60); raw=resp.read()
if resp.headers.get("Content-Encoding")=="gzip": raw=gzip.decompress(raw)
j=json.loads(raw)
print("code",j.get("code"),"n",len(j.get("data",[])))
print(json.dumps(j["data"][:2],ensure_ascii=False)[:800])
json.dump(j["data"],open("fs.json","w"))
