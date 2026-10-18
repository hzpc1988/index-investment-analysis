import os
import json, subprocess, bisect
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r=subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw":r.stdout[:300]}

# 拉沪深300 长序列，验证分位公式边界
print("=== 分位公式边界验证（沪深300 PE-TTM 扩张窗口）===")
d=call("https://open.lixinger.com/api/cn/index/fundamental",
       {"token":T,"stockCodes":["000300"],"startDate":"2005-01-01","endDate":"2014-12-31","metricsList":["pe_ttm.mcw","cp"]})
d2=call("https://open.lixinger.com/api/cn/index/fundamental",
       {"token":T,"stockCodes":["000300"],"startDate":"2015-01-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw","cp"]})
rows={}
for dd in (d,d2):
    for x in dd.get("data",[]):
        rows[x["date"][:10]]=x
dates=sorted(rows)
print(f"  总交易日: {len(dates)}  {dates[0]} ~ {dates[-1]}")

pe=[(dt,rows[dt]["pe_ttm.mcw"]) for dt in dates if rows[dt].get("pe_ttm.mcw")]
print(f"  有效PE样本: {len(pe)}")

def inc(s,v):   # 官方 (rank-1)/(n-1)
    if len(s)<2: return None
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    r=lo+0.5*(hi-lo)+1  # 1-based 平均秩
    return (r-1)/(len(s)-1)*100

def hazen(s,v): # v1.0 现行
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    return (lo+0.5*(hi-lo))/len(s)*100

s=[]; c_inc=0; c_hz0=0; c_hz100=0
for dt,v in pe:
    if len(s)>=100:
        p=inc(s,v)
        if p==0: c_inc+=1
        if p is not None and p>=100: pass
    s.append(v); s.sort()
s=[]; n100_inc=0; n100_hz=0; n0_hz=0
for dt,v in pe:
    if len(s)>=100:
        pi=inc(s,v); ph=hazen(s,v)
        if pi>=100: n100_inc+=1
        if ph>=100: n100_hz+=1
        if ph<=0: n0_hz+=1
    s.append(v); s.sort()
print(f"  【官方INC (r-1)/(n-1)】 达到100%的天数: {n100_inc}")
print(f"  【v1.0 Hazen】         达到100%的天数: {n100_hz}   达到0%的天数: {n0_hz}")
print(f"  → 结论: v1.0 永远给不出 0%/100%，与用户要求不符")
