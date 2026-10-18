# -*- coding: utf-8 -*-
"""倍数分母口径核对
官方公式：PE=∑市值/∑滚动净利润、PB=∑市值/∑归属于母公司的净资产、PS=∑市值/∑滚动营业收入
本脚本把 mc÷倍数 与财报各口径字段比对，确认市值加权口径下各倍数用的是哪套字段。
注意：mc÷倍数 只是公式移项，仅作一次性口径自检，非生产链路方法。
"""
import json, os, subprocess, statistics

T = os.environ["LIXINGER_TOKEN"]  # 已脱敏

def call(path, body):
    r = subprocess.run(['curl','-s','--compressed','-m','90','-X','POST',
        'https://open.lixinger.com/api/' + path,
        '-H','Content-Type: application/json','-H','Accept-Encoding: gzip',
        '-d', json.dumps(body)], capture_output=True, text=True)
    try: return json.loads(r.stdout)
    except Exception: return {'raw': r.stdout[:300]}

TARGETS = [('cn','000300','hybrid'),('cn','000905','hybrid'),('cn','000016','hybrid'),
           ('cn','399006','hybrid'),('cn','000852','hybrid'),
           ('hk','HSI','hybrid'),('us','.INX','non_financial')]

acc = {k: [] for k in ['PB_toe','PB_gm','PE_np','PE_npat','PS_toi','PS_oi']}
print('%-12s %-7s %7s %7s %7s %7s %7s' % ('报告期','指数','PB/权益合计','PB/归母','PE/总NP','PE/归母NP','PS/toi'))
for area, code, fsp in TARGETS:
    r = call(f'{area}/index/fs/{fsp}', {'token':T,'stockCodes':[code],
        'startDate':'2025-01-01','endDate':'2025-12-31',
        'metricsList':['q.ps.toi.ttm','q.ps.oi.ttm','q.bs.toe.t',
                       'q.bs.tetshaoehopc.t','q.ps.np.ttm','q.ps.npatshaoehopc.ttm']})
    frows = r.get('data') or []
    if not frows:
        print('%-12s %-7s  NO FS DATA %s' % ('-', code, json.dumps(r.get('error'), ensure_ascii=False)[:80]))
        continue
    v = call(f'{area}/index/fundamental', {'token':T,'stockCodes':[code],
        'startDate':'2025-01-01','endDate':'2025-12-31',
        'metricsList':['pb.mcw','pe_ttm.mcw','ps_ttm.mcw','mc']})
    vd = {}
    for x in (v.get('data') or []):
        vd[x['date'][:10]] = x
    if not vd:
        print('%-12s %-7s  NO VAL DATA' % ('-', code)); continue
    vkeys = sorted(vd)
    for row in frows:
        k = row['date'][:10]
        cand = [d for d in vkeys if d >= k]
        if not cand: continue
        x = vd[cand[0]]; mc = x['mc']; q = row['q']
        if not all([x.get('pb.mcw'), x.get('pe_ttm.mcw'), x.get('ps_ttm.mcw')]): continue
        imp_pb = mc / x['pb.mcw']; imp_pe = mc / x['pe_ttm.mcw']; imp_ps = mc / x['ps_ttm.mcw']
        toe = q['bs']['toe']['t']; gm = q['bs']['tetshaoehopc']['t']
        np_ = q['ps']['np']['ttm']; npat = q['ps']['npatshaoehopc']['ttm']
        toi = q['ps']['toi']['ttm']; oi = q['ps']['oi']['ttm']
        vals = [imp_pb/toe, imp_pb/gm, imp_pe/np_, imp_pe/npat, imp_ps/toi, imp_ps/oi]
        for key, val in zip(acc, vals): acc[key].append(val)
        print('%-12s %-7s %7.4f %7.4f %7.4f %7.4f %7.4f' % (k, code, *vals[:5]))

print('\n=== 汇总 ===')
NAME = {'PB_toe':'PB 隐含净资产 ÷ q.bs.toe.t（权益合计）',
        'PB_gm':'PB 隐含净资产 ÷ q.bs.tetshaoehopc.t（归母权益）',
        'PE_np':'PE 隐含净利润 ÷ q.ps.np.ttm（净利润）',
        'PE_npat':'PE 隐含净利润 ÷ q.ps.npatshaoehopc.ttm（归母净利润）',
        'PS_toi':'PS 隐含营收 ÷ q.ps.toi.ttm（总营收）',
        'PS_oi':'PS 隐含营收 ÷ q.ps.oi.ttm（营业收入）'}
for key in ['PB_toe','PB_gm','PE_np','PE_npat','PS_toi','PS_oi']:
    v = acc[key]
    if not v: continue
    print('  %-42s n=%2d  mean=%.4f  med=%.4f  min=%.4f  max=%.4f  |偏差|中位=%.2f%%' % (
        NAME[key], len(v), sum(v)/len(v), statistics.median(v), min(v), max(v),
        statistics.median([abs(x-1) for x in v])*100))
