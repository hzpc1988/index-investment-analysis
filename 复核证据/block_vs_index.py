#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
E22 双轨抽样方法示意（block bootstrap vs 按指数重抽样）

不依赖网络，用合成数据演示两种抽样单位下"有效样本/置信区间"的差异。
真实运行需把 synth_* 换成 557 指数实测序列与收益矩阵。
"""
import numpy as np

rng = np.random.default_rng(42)

# ---------- 轨道 ①：单指数（沪深300）时间序列 ----------
# 4800 个交易日；日收益带轻微自相关，252 日持有后重叠严重
n_day = 4800
hold = 252
eps = rng.normal(0, 0.011, n_day + hold)
daily = 0.0003 + eps
cum = np.cumsum(daily)
hold_ret = cum[hold:] - cum[:-hold]          # 每个交易日起始的 1 年持有收益
nominal_n = len(hold_ret)                     # 约 4548

# 名义 t 值（错误：假设独立）
t_naive = hold_ret.mean() / (hold_ret.std(ddof=1) / np.sqrt(nominal_n))

# 有效独立样本 ≈ 总跨度 / 持有期
span_years = n_day / 242.0
eff_n = int(span_years / 1.0)                 # 每 1 年算 1 个独立观测

# block bootstrap：块长 = 持有期，整块有放回抽 1000 次
nboot, block = 1000, hold
nblocks = max(1, nominal_n // block)
boot = np.empty(nboot)
for b in range(nboot):
    idx = rng.integers(0, max(1, nominal_n - block), nblocks)
    pick = np.concatenate([hold_ret[i:i + block] for i in idx])
    boot[b] = pick.mean()
ci_block = np.percentile(boot, [2.5, 97.5])

# ---------- 轨道 ②：跨指数（507 只）横截面 ----------
n_index = 507
# 每只指数自带一个"该指数该档均值"（指数间独立）
per_index = rng.normal(0.06, 0.09, n_index)
t_index = per_index.mean() / (per_index.std(ddof=1) / np.sqrt(n_index))
boot2 = np.array([rng.choice(per_index, n_index, replace=True).mean() for _ in range(nboot)])
ci_index = np.percentile(boot2, [2.5, 97.5])

print("=" * 60)
print("轨道 ①  单指数（沪深300）时间序列  —— block bootstrap")
print(f"  名义样本 N            : {nominal_n}")
print(f"  有效独立 N (≈年数)     : {eff_n}")
print(f"  名义 t（错误，假设独立）: {t_naive:.1f}   ← 虚高")
print(f"  平均持有收益           : {hold_ret.mean()*100:+.2f}%")
print(f"  block bootstrap 95%CI  : [{ci_block[0]*100:+.2f}%, {ci_block[1]*100:+.2f}%]")
print("=" * 60)
print("轨道 ②  跨指数（507 只）横截面 —— 按指数重抽样")
print(f"  有效样本 = 指数只数     : {n_index}")
print(f"  指数间独立 t            : {t_index:.1f}")
print(f"  平均（跨指数）          : {per_index.mean()*100:+.2f}%")
print(f"  按指数重抽样 95%CI      : [{ci_index[0]*100:+.2f}%, {ci_index[1]*100:+.2f}%]")
print("=" * 60)
print("结论：单指数无横向替代样本 → 只能 block；跨指数有 507 个天然独立标的 → 按指数抽。")
