"""复核 E4/E5/E6/E7/E24：元字段、指数总数、加权口径、参数名。
用法: python3 probe_meta.py <TOKEN>
"""
import os
import json, subprocess, sys

T = sys.argv[1] if len(sys.argv) > 1 else os.environ["LIXINGER_TOKEN"]


def call(path, body):
    r = subprocess.run(["curl", "-s", "--compressed", "-m", "40", "-X", "POST",
                        f"https://open.lixinger.com/api/{path}",
                        "-H", "Content-Type: application/json",
                        "-H", "Accept-Encoding: gzip",
                        "-d", json.dumps(body)], capture_output=True, text=True)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"raw": r.stdout[:200]}


print("=== E4 指数总数 ===")
total = 0
for area in ["cn", "hk", "us"]:
    d = call(f"{area}/index", {"token": T})
    n = len(d.get("data") or [])
    total += n
    print(f"  {area}: {n}")
print(f"  合计: {total}")

print("\n=== E5 元字段键名（cn 沪深300）===")
d = call("cn/index", {"token": T, "stockCodes": ["000300"]})
row = (d.get("data") or [{}])[0]
keys = list(row.keys())
print(f"  字段数: {len(keys)}")
print(f"  键名: {keys}")
print(f"  含 baseDate: {'baseDate' in keys}")
print(f"  含 basePoint: {'basePoint' in keys}")

print("\n=== E7 参数名单复数对比 ===")
d1 = call("cn/index", {"token": T, "stockCodes": ["000300"]})
print(f"  stockCodes(复数) -> {len(d1.get('data') or [])} 条  "
      f"首条={((d1.get('data') or [{}])[0]).get('stockCode')}")
d2 = call("cn/index", {"token": T, "stockCode": "000300"})
print(f"  stockCode(单数)  -> {len(d2.get('data') or [])} 条  "
      f"首条={((d2.get('data') or [{}])[0]).get('stockCode')}  <-- 应为全部指数=静默失效")

print("\n=== E6 加权字段可用性 ===")
for m in ["pe_ttm.mcw", "pe_ttm.ew", "pe_ttm.avg", "pe_ttm.ewp"]:
    d = call("cn/index/fundamental", {"token": T, "stockCodes": ["000300"],
                                     "startDate": "2024-01-02", "endDate": "2024-01-02",
                                     "metricsList": [m]})
    ok = d.get("code") == 1
    print(f"  {m:14s} -> {'OK' if ok else 'FAIL'}")

print("\n=== E24 加权口径 PE 差异（沪深300 @2024-01-02）===")
d = call("cn/index/fundamental", {"token": T, "stockCodes": ["000300"],
                                 "startDate": "2024-01-02", "endDate": "2024-01-02",
                                 "metricsList": ["pe_ttm.mcw", "pe_ttm.ew", "pe_ttm.avg", "cp", "mc"]})
row = (d.get("data") or [{}])[0]
for k, v in row.items():
    print(f"  {k}: {v}")

print("\n=== E27 发布日 launchDate 实测 ===")
for area, codes in [("cn", ["000300", "000905", "000016", "000852"]),
                    ("hk", ["HSI", "HSCEI"]),
                    ("us", ["SPX"])]:
    d = call(f"{area}/index", {"token": T, "stockCodes": codes})
    for x in (d.get("data") or []):
        print(f"  {area} {x.get('stockCode'):8s} {x.get('name'):16s} -> {x.get('launchDate')}")
