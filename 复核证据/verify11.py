import bisect
# 官方公式本质：并列时用"平均秩"
def inc(s,v):
    lo=bisect.bisect_left(s,v); hi=bisect.bisect_right(s,v)
    if hi-lo==1:  # 无并列
        return lo/(len(s)-1)*100
    else:         # 有并列：平均秩
        r=(lo+hi-1)/2  # 0-based 平均秩
        return r/(len(s)-1)*100
s=sorted([1.0,1.1,2.2,3.3,4.4,11.1])
print("官方wiki例子: 值=3.3, 11个数的简化版")
# 用官方原例: 1.1,3.1,...,11.1 等11个
vals=sorted([1.1,3.1,4.1,5.1,6.1,7.1,8.1,9.1,10.1,11.1,2.1])
for v in vals:
    print(f"  v={v:5.1f}  0-based index={vals.index(v):2d}  INC={(vals.index(v))/(len(vals)-1)*100:6.2f}%")
print()
print("官方原文：3.1排名第3位 → (3-1)/(11-1)=20% 。上面 3.1 的分位 =", (vals.index(3.1))/(len(vals)-1)*100, "%  ✓一致")
