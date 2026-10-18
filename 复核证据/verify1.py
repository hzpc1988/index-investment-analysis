import os
import json, subprocess

T = os.environ["LIXINGER_TOKEN"]
URL = "https://open.lixinger.com/api/cn/index/fs/hybrid"

def call(body):
    r = subprocess.run(["curl","-s","--compressed","-m","40","-X","POST",URL,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw": r.stdout[:300]}

# 核心验证1: 利润表 ttm 有没有 _r 变体
print("=== 验证1: TTM 是否存在 _r 回溯变体 ===")
for m in ["q.ps.np.ttm","q.ps.np.ttm_r","q.ps.np.ttm_t","q.ps.np.ttm_y2y","q.ps.np.ttm_c2c"]:
    d = call({"token":T,"stockCodes":["000300"],"startDate":"2024-01-01","endDate":"2024-12-31","metricsList":[m]})
    ok = d.get("code")==1 and d.get("data")
    print(f"  {m:22s} -> {'OK' if ok else 'FAIL: '+str(d.get('error') or d.get('message'))[:70]}")

# 核心验证2: toe 是否有 t / t_r 两个变体
print()
print("=== 验证2: 资产负债表 toe 的 t / t_r 变体 ===")
for m in ["q.bs.toe.t","q.bs.toe.t_r","q.bs.toe","q.bs.tetshaoehopc.t","q.bs.tetshaoehopc.t_r"]:
    d = call({"token":T,"stockCodes":["000300"],"startDate":"2023-01-01","endDate":"2024-12-31","metricsList":[m]})
    ok = d.get("code")==1 and d.get("data")
    extra=""
    if ok:
        vals=[(x.get("date","")[:10], x.get(m)) for x in d["data"]]
        extra=" 样本: "+str(vals[:3])
    print(f"  {m:26s} -> {'OK' if ok else 'FAIL: '+str(d.get('error') or d.get('message'))[:60]}{extra}")
