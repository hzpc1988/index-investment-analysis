# 功能二 条件（5）上线审计报告

- 日期：2026-10-30
- 版本：v184
- 范围：功能二「筛选指数基金ETF」条件（5）
- 变更：新增财务指标最新报告期必须上升

## 一、条件（5）口径

对当前 PE/PB/PS 中分位 ≤20% 的每个估值指标：

| 估值指标 | 财务字段 | 判定 |
|---|---|---|
| PE-TTM | 归母净利润TTM `q.ps.npatshaoehopc.ttm` | 最新报告期 > 上一报告期 |
| PB-TTM | 归母净资产 `q.bs.tetshaoehopc.t`（美股按 §3.5.2 fallback） | 最新期末时点值 > 上一期末时点值 |
| PS-TTM | 营业总收入TTM `q.ps.toi.ttm` | 最新报告期 > 上一报告期 |

- 上述“上升”均为**严格大于**。
- 财务口径为**指数口径**，取截至计算日已披露的最新两期。
- 缺财务、不足两期、字段缺失：记**未判定**，不得视为通过。
- 只对已通过条件1~4的候选取财报，避免全量 557 只白取。

## 二、代码核查

| 文件 | 检查项 | 结果 |
|---|---|---|
| `screen.py` | `PARAMS["require_c5_fin_growth"]` | **True** |
| `screen.py` | `Row.c6` 字段 | 已加入 |
| `screen.py` | `c5_financial_growth()` | 字段映射、严格大于、归母→总权益→mc/pb 兜底 |
| `screen.py` | `screen_one()` 末段 | 通过条件1~4后才取 FS |
| `screen.py` | `selected.csv` | 新增“条件5（财务增长）”列 |
| `screen.py` | `report.html` | 新增“条件5 财务增长”列 |
| `screen.py` | `report.md` | 新增条件5列 |
| `screen.py` | `results.json` | Row 内含 `c6` 明细 |

### 净资产字段根因

不是“净资产缺失”，而是跨市场/海外指数的财报接口返回：

```text
q.bs.toe.t     总权益（存在）
q.bs.tetshaoehopc.t  归母净资产（该指数不返回）
```

原逻辑只请求/接受 `tetshaoehopc.t`，所以误判缺字段。  
功能二已改为显式请求 `q.bs.toe.t`，按“归母优先、总权益兜底、最后 mc/pb”归一化；`contracts.normalize_fin` 的兜底开关默认关闭，功能一/三不受影响。

## 三、文字核查

| 位置 | 结果 |
|---|---|
| 架构方案 §1.3（5） | 已加入，字段/严格大于/未判定说明齐全 |
| 架构方案 §1.3 结论 | “四条”改为“五条” |
| 架构方案 §4.6 | 条件5关系已补 |
| 架构方案 §4.9 | 新增条件5专项说明 |
| `docs/BENCHMARKS.md` | 已更新本次全量结果 |

## 四、功能隔离

本变更只触及：

```text
screen.py
架构论证方案.md
docs/BENCHMARKS.md
本次审计报告
版本载体
```

未改动：

```text
analyze.py       功能一
distribution.py  功能三
stats/criteria.py 条件3/4统计逻辑
stats/percentile.py
```

功能一、功能三的取数、口径和输出不受影响。

## 五、全量运行

命令：

```bash
python screen.py --screen-only --workers 8 --out _screen_c5_v184
```

参数：

```json
{
  "max_quarters": 8,
  "current_window": 0.02,
  "require_c5_fin_growth": true,
  "rule_version": "184"
}
```

结果：

| 项目 | 数值 |
|---|---:|
| 扫描指数 | 557 |
| 判定 | 557 |
| 入选 | **15** |
| 否决 | **542** |
| 未判定 | **0** |
| 规模未核实 | 0 |
| 用时 | 200 秒 |

### 15 只入选

```text
中证A50
中证数据
金融科技
中证科技
CS电池
装备产业
计算机 H30182
软件指数
中小板指
创业板指
创业大盘
创成长
民企100
创业板50
CS新能车
```

### 原 3 只缺字段指数

```text
中国互联网30 930604
全球中国互联网 930796
中国互联网50 H30533
```

这 3 只的财报接口返回的是总权益 `q.bs.toe.t`，不是 `q.bs.tetshaoehopc.t`；功能二显式请求 toe，并按“归母→总权益→mc/pb”归一化，按条件5实际方向判定；本次未判定 0。

## 六、自动测试

| 检查 | 结果 |
|---|---|
| `stats/test_platform.py` | 通过 |
| `stats/test_number_contract.py` | 通过 |
| `ci_check.py --quick` | 通过 |

## 七、结论

**PASS**

- 条件（5）文字已写入架构方案 §1.3、§4.6、§4.9。
- 条件（5）代码已进入 `screen.py`，并在 CSV/HTML/MD/results.json 全链路输出。
- 全量运行：557 扫描 / 15 入选 / 542 否决 / 0 未判定。
- 功能一、功能三未被改动。
