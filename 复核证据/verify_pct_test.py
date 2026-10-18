import json, bisect, statistics as st

rows = json.load(open("hs300.json"))
pe = [r["pe_ttm.mcw"] for r in rows if "pe_ttm.mcw" in r]
print("n =", len(pe))

# --- v1.0 公式：并列取中位秩，分母 n ---
def pct_v10(s, v):
    lo = bisect.bisect_left(s, v); hi = bisect.bisect_right(s, v)
    return (lo + 0.5*(hi-lo)) / len(s)
# --- (a) (rank-1)/(n-1)  PERCENTRANK.INC  最低=0 最高=1 ---
def pct_a(s, v):
    lo = bisect.bisect_left(s,v); hi = bisect.bisect_right(s,v)
    r = lo + 0.5*(hi-lo)          # 平均秩（1-based 由 lo 决定）
    n = len(s)
    return (r-1)/(n-1) if n>1 else 0.0
# --- (b) rank/n  PERCENTRANK.EXC 右连续经验CDF ---
def pct_b(s, v):
    hi = bisect.bisect_right(s, v)
    return hi/len(s)
    # 说明：EXC 用 <=v 的计数 / n
# --- (b2) 左连续 rank/n，rank=<=v的计数 等价上面；
# --- (c) (rank-0.5)/n 中位秩 Hazen ---
def pct_c(s, v):
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    r=lo+0.5*(hi-lo)+0.5   # 1-based 平均秩
    return r/len(s)-0.0, (r-0.5)/len(s)

# 用真实数据：对任意一天，v = 当日 PE，s = 扩张窗口[0..i]
print("\n== 全历史滚动，看 min/max 是否触及 0/100% ==")
for name,f in [("v1.0 并列中位秩 /n",pct_v10),
               ("(a) INC (r-1)/(n-1)",pct_a),
               ("(b) EXC rank/n",pct_b)]:
    vals=[]
    for i in range(100, len(pe)):
        s = sorted(pe[:i+1]); v = pe[i]
        vals.append(f(s,v))
    print(f"{name:28s} min={min(vals):.6f}  max={max(vals):.6f}  第100日={vals[0]:.4f}")
