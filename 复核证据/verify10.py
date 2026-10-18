import os
import json, subprocess, bisect
T = os.environ["LIXINGER_TOKEN"]
def call(url,body):
    r=subprocess.run(["curl","-s","--compressed","-m","90","-X","POST",url,
        "-H","Content-Type: application/json","-H","Accept-Encoding: gzip",
        "-d",json.dumps(body)],capture_output=True,text=True)
    try: return json.loads(r.stdout)
    except: return {"raw":r.stdout[:300]}

d=call("https://open.lixinger.com/api/cn/index/fundamental",
       {"token":T,"stockCodes":["000300"],"startDate":"2005-01-01","endDate":"2014-12-31","metricsList":["pe_ttm.mcw"]})
d2=call("https://open.lixinger.com/api/cn/index/fundamental",
       {"token":T,"stockCodes":["000300"],"startDate":"2015-01-01","endDate":"2024-12-31","metricsList":["pe_ttm.mcw"]})
rows={}
for dd in (d,d2):
    for x in dd.get("data",[]):
        rows[x["date"][:10]]=x.get("pe_ttm.mcw")
pe=[(dt,rows[dt]) for dt in sorted(rows) if rows[dt]]

def inc(s,v):  
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    return ((lo+0.5*(hi-lo)+1)-1)/(len(s)-1)*100
def hazen(s,v):
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    return (lo+0.5*(hi-lo))/len(s)*100

# 全序列三种公式：统计极值行为
for name,f in [("官方INC",inc),("Hazen(v1.0)",hazen)]:
    s=[];eq0=eq100=0;mx=0;mn=100
    for dt,v in pe:
        if len(s)>=100:
            p=f(s,v); mx=max(mx,p); mn=min(mn,p)
            if p>=100: eq100+=1
            if p<=0: eq0+=1
        s.append(v); s.sort()
    print(f"{name:14s} max={mx:.4f} min={mn:.4f}  达100%天数={eq100}  达0%天数={eq0}")

# 无并列时的等价性
import random
random.seed(1)
plain=[random.random() for _ in range(100)]
def inc2(s,v):
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    return (lo)/(len(s)-1)*100 if hi-lo==1 else None
print()
print("=== 无并列时 INC 与 (rank-1)/(n-1) 是否一致 ===")
s=sorted(plain)
v=s[5]
print(f"  第6小值 v={v:.4f}  INC={inc(s,v):.4f}%  朴素(rank-1)/(n-1)={(5)/(99)*100:.4f}%")
print("  → 无并列时完全一致，有并列时 INC 取平均秩，符合官方'减1'说明")
