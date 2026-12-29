# -*- coding: utf-8 -*-
"""v449 独立审计器的 oracle 检查：最新分位 rank / C5 / ETF 全量覆盖。

只看冻结字节（manifest/blobs/results/oracle_inputs.gz），不导入任何生产计算/
渲染/取数模块；只调用独立 `audit_oracle` 与 `calc_oracle` 纯函数。覆盖率写进
audit_report；有 P0 应审行未覆盖即失败。
"""
from __future__ import annotations

import csv
import gzip
import html as html_lib
import json
import pathlib
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import audit_oracle as AO
import calc_oracle as CO
import report_contract as C

_ETF_PRUNED_TEXT = "规模比已选ETF小，其他没查；不等于不合格。"

_DIST_ZONES = ("低估", "次低", "中", "次高", "高估")
_DIST_COUNT_COLS = tuple(z + "只数" for z in _DIST_ZONES)
_DIST_MD_HEADER = ("日期",) + _DIST_ZONES + _DIST_COUNT_COLS + ("计入指数数", "中位数")


def _etf_dec(value: Any):
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _etf_ev_tie(x: dict[str, Any]) -> dict[str, Any]:
    """从冻结候选字段独立构造同规模择优输入（不导入生产模块）。"""
    def _dec(value: Any):
        if value is None or isinstance(value, bool):
            return None
        try:
            d = Decimal(str(value).strip().replace(",", ""))
        except (InvalidOperation, ValueError):
            return None
        return d if d.is_finite() else None

    fee_ok = (x.get("fee_complete") is True and x.get("fee") is not None
              and not x.get("fee_missing_components"))
    fee = _dec(x.get("fee")) if fee_ok else None
    if fee is None:
        fee_ok = False
    prem = _dec(x.get("premium_pct"))
    if prem is not None:
        prem = abs(prem)
    amt = _dec(x.get("amount_avg_20d"))
    return {
        "fee_pct": str(fee) if fee is not None and fee_ok else None,
        "fee_comparable": bool(fee_ok),
        "premium_abs": str(prem) if prem is not None else None,
        "premium_basis": str(x.get("premium_basis") or ""),
        "amount_avg_20d": str(amt) if amt is not None else None,
        "shares_date": str(x.get("shares_date") or "")[:10],
        "nav_date": str(x.get("nav_date") or "")[:10],
        "trade_date": str(x.get("trade_date") or "")[:10],
        "size_window_valid": bool(x.get("size_window_valid", True)),
    }


def _check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> None:
    row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    row.update(extra)
    checks.append(row)


def _role_path(manifest: dict[str, Any], role: str) -> str:
    for a in manifest.get("artifacts") or []:
        if a.get("role") == role:
            return str(a.get("path") or "")
    return ""


def _c5_evidence_issues(row: dict[str, Any], c6: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    oi = c6.get("oracle_inputs")
    if not isinstance(oi, dict):
        return ["c6 缺少 oracle_inputs"]
    # 1) 报告期与季度间隔独立复算
    periods = c6.get("periods")
    if isinstance(periods, list) and len(periods) == 2 and not oi.get("insufficient_periods"):
        try:
            gap = AO.quarter_index(str(periods[1])) - AO.quarter_index(str(periods[0]))
            if gap != oi.get("period_gap"):
                issues.append(f"period_gap={oi.get('period_gap')} != 报告期复算 {gap}")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"periods 非法：{type(exc).__name__}")
    # 2) 缺口状态与 c6.gap_states 一致
    if "gap_states" in c6 and list(c6.get("gap_states") or []) != list(oi.get("gap_states") or []):
        issues.append("oracle_inputs.gap_states 与 c6.gap_states 不一致")
    # 3) 指标端点独立比较 confirmed_decline / missing_fields
    pairs = c6.get("metric_pairs")
    if isinstance(pairs, dict) and pairs:
        missing = False
        decline = False
        for m, pair in pairs.items():
            if not isinstance(pair, dict):
                issues.append(f"metric_pairs.{m} 非法")
                continue
            prev, cur = pair.get("prev"), pair.get("current")
            if prev is None or cur is None:
                missing = True
                continue
            try:
                if Decimal(str(cur)) <= Decimal(str(prev)):
                    decline = True
            except (InvalidOperation, ValueError):
                issues.append(f"metric_pairs.{m} 非数值")
        if missing != bool(oi.get("missing_fields")):
            issues.append(f"missing_fields={oi.get('missing_fields')} != 端点复算 {missing}")
        if decline != bool(oi.get("confirmed_decline")):
            issues.append(f"confirmed_decline={oi.get('confirmed_decline')} != 端点复算 {decline}")
    elif oi.get("confirmed_decline") or oi.get("missing_fields"):
        issues.append("c6 缺少 metric_pairs 却声明 decline/missing")
    # 4) G 异常标记必须有结构化异常报告期证据
    anomalies = c6.get("anomaly_periods")
    if bool(oi.get("g_anomaly")) != bool(anomalies):
        issues.append(f"g_anomaly={oi.get('g_anomaly')} != anomaly_periods 证据")
    return issues


_DIST_METHOD_NOTES = (
    '全市场合并：A股、港股、美股所有纳入本次取数的指数合为一套、同一池；每指数一票，不按规模加权；PE、PB、PS 分母各自独立。',
    '最新交易日：按各市场官方/权威交易日历，不晚于当前当地日期的最近一个交易日；盘中可为当天，不要求已收盘；周末节假日取此前交易日。最新交易日是日历事实，不代表T日数据齐全；具体指数/指标/字段实际采用值所属日为最新数据日期，不晚于该市场最新交易日，可为T/T-1/T-2，只在明细标注。历史指定日期时叫指定历史交易日。',
    '全市场估值分布最新统计日：A股和港股在当日均真实开市，且对PE/PB/PS都有至少一个有效计入样本（当日有效分位且已取得进入分区资格，分母>0）的最近一个共同交易日；美股仅1只，不作为决定门槛，当日有真实有效计入样本才参与，无则标未参与，不前填/不复制/不补票。若三指标无同一可用日，按指标分别列示各自最新可用日，不硬凑统一日期。默认图每一天也要求该指标当日A股和港股均真实开市且各有有效计入样本；不满足的历史日保留在完整轴/原始全量CSV。它也是顶部汇总与默认主图所用统计日（具体日期见页头）。',
    '后台完整日期轴：取本次成功加载指数中实际有有效计票（当日有效分位且已取得进入分区资格，分母>0）的交易日并集，按日升序去重；各指标当日分母>0才有行，为0不出行、不画0、不补自然日、不前填、不跨市场补票。每个日期在完整CSV与history清单保存A股/港股/美股各贡献只数、总分母、参与市场集合、三市场是否都有样本/部分市场；真实低分母日保留，不做95%分位裁剪。PE/PB/PS各自保留真实末端，不强制最小末日对齐。',
    '默认图范围与统计日之后：顶部汇总、默认主图只到全市场估值分布最新统计日；该日之后及未满足A/H开市或双市场有效计入的日期仍保留在完整日期轴、原始全量CSV（distribution_PE/PB/PS.csv）、history清单和审计中，不进入默认图，也不删除。默认图CSV（distribution_*_main.csv）、number_manifest.main_metrics与页面顶部汇总只用默认图范围；原始全量CSV与history清单保留全部实际日期；不得暗删尾日。',
    '暖机与分区：不按日历补空行；暖机按每只指数自身该指标序列累计有效观测（非缺失、非零）计，累计满100个有效观测才产生首个分位；历史分位曾≤20%且曾>80%后进入五区。',
    'PC估值排序：非负值在前、负值在后，同号内升序；负值保留并按更高估值处理；PE/PB/PS 倍数 0 视为无效（无定义、无法计算），按缺失处理、不排最低；并列取平均秩。',
    '零值与财务原值：PE/PB/PS 倍数 0 无定义（无法计算）；净利润为 0 是有效财务事实，财务原值 0/负值原样保留，不因 PE 分母为 0 而删除或改写。',
    '中位数：每日横截面中位按同一PC估值排序、偶数取中间偏低；中位历史分位仅在该指标默认图有效日期序列（当日A/H真实开市、双方有效计入>0且不晚于最新统计日）上对每日横截面中位序列做扩张分位，被排除的休市/单边日期不参与基准；不是各指数分位的中位数。',
    '有效样本：暖机按每只指数该指标累计有效观测（非缺失、非零）计，满100个才出首个分位；空值、零值不占有效观测、不参与排序；不按日历补空行。“满100行”不再单独作为门槛。',
    '历史起点：分位从各指数实际最早可用有效日频起算，自实际上市日起取数，不以2000-01-01作业务截断；上市日早于最早可用日时，最早可用日与缺口见“数据起点与历史缺口”，不以上市日冒充数据起点。',
    '计入：仅当该指数在该指标当日有有效分位且已进入五区时计入；PE、PB、PS各自统计，缺失不补值、不沿用停牌值、不跨市场补日。',
    '显示与截窗：显示占比用最大余数法配平到合计100.00%，只改显示值，不回写原始只数或原始占比；原始只数见CSV、工具提示和五区明细。时间按钮（全部/近20/15/10/5年）只在默认图范围切时间窗，默认显示近20年；不满足默认图门槛的日期仅留在原始全量CSV/history，不进入页面。',
)


def _dist_pct_bps(value: Any) -> int | None:
    """把 41.03%/41.03/41.03% 文本或百分数点数值转为精确整数基点。"""
    s = str(value).strip()
    if s.endswith("%"):
        s = s[:-1].strip()
    try:
        d = Decimal(s) * 100
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d != d.to_integral_value():
        return None
    return int(d)


def _dist_balance_bps(counts: list[int]) -> list[int]:
    """独立最大余数配平：整数基点，余数并列固定按低估→…→高估。"""
    if len(counts) != 5 or any(isinstance(x, bool) or not isinstance(x, int) or x < 0
                               for x in counts):
        raise ValueError("counts 非法")
    total = sum(counts)
    if total <= 0:
        raise ValueError("zero denominator")
    quots: list[int] = []
    rems: list[int] = []
    for k in counts:
        q, r = divmod(k * 10000, total)
        quots.append(q)
        rems.append(r)
    left = 10000 - sum(quots)
    for i in sorted(range(5), key=lambda idx: (-rems[idx], idx))[:left]:
        quots[i] += 1
    return quots


def _dist_int(value: Any) -> int | None:
    s = str(value).strip()
    return int(s) if re.fullmatch(r"\d+", s) else None


def _dist_clean_text(fragment: str) -> str:
    text = html_lib.unescape(re.sub(r"<[^>]+>", " ", fragment))
    return re.sub(r"\s+", " ", text).strip()


def _dist_md_tables(md: str) -> dict[str, dict[str, Any]]:
    """独立解析 Markdown 的 PE/PB/PS 最近120日表。"""
    out: dict[str, dict[str, Any]] = {}
    for label in ("PE", "PB", "PS"):
        m = re.search(rf"(?ms)^## {label}-TTM\s*\n(.*?)(?=^## |\Z)", md)
        if not m:
            continue
        lines = m.group(1).splitlines()
        hi = next((i for i, line in enumerate(lines)
                   if line.strip().startswith("| 日期 |")), None)
        if hi is None or hi + 1 >= len(lines):
            continue
        header = [x.strip() for x in lines[hi].strip().strip("|").split("|")]
        rows: list[list[str]] = []
        for line in lines[hi + 2:]:
            if not line.strip().startswith("|"):
                if rows:
                    break
                continue
            rows.append([x.strip() for x in line.strip().strip("|").split("|")])
        out[label] = {"header": header, "rows": rows}
    return out


def _audit_distribution_formats(dist_html: str, blobs: dict[str, bytes],
                                manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """独立核对报告格式：原始只数可复算、最大余数配平三面一致、说明存在。

    不导入生产渲染器或分布函数；只读已封存的 CSV/Markdown/内嵌 HTML。
    """
    checks: list[dict[str, Any]] = []

    def add(cid: str, ok: bool, **extra: Any) -> None:
        _check(checks, cid, ok, **extra)

    def role_bytes(role: str) -> bytes | None:
        for ent in manifest.get("artifacts") or []:
            if isinstance(ent, dict) and ent.get("role") == role:
                return blobs.get(str(ent.get("path") or ""))
        return None

    hm_raw = role_bytes("distribution/history_manifest.json")
    nm_raw = role_bytes("distribution/number_manifest.json")
    try:
        hm = json.loads((hm_raw or b"{}").decode("utf-8"))
        nm = json.loads((nm_raw or b"{}").decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        add("distribution.format.inputs", False, error=f"{type(exc).__name__}: {exc}")
        return checks
    csv_bps: dict[str, dict[str, list[int]]] = {}
    csv_counts: dict[str, dict[str, list[int]]] = {}
    csv_dates: dict[str, list[str]] = {}
    csv_rows_all: dict[str, list[dict[str, str]]] = {}
    csv_errors: dict[str, list[str]] = {}
    new_mode = isinstance(nm, dict) and (
        "main_metrics" in nm or "latest_stats_day" in nm)
    main_dates: dict[str, list[str]] = {}
    main_rows_all: dict[str, list[dict[str, str]]] = {}
    stats_by = (nm.get("stats_day_by_metric") or {}) if new_mode else {}

    for label in ("PE", "PB", "PS"):
        bad: list[str] = []
        raw = role_bytes(f"distribution/distribution_{label}.csv")
        if raw is None:
            add(f"distribution.csv.raw_counts.{label}", False, error="CSV 缺失")
            continue
        rows = list(csv.DictReader(raw.decode("utf-8-sig").splitlines()))
        required = {"日期", "计入指数数", *_DIST_COUNT_COLS, *[z + "占比" for z in _DIST_ZONES]}
        if not rows:
            bad.append("CSV 为空")
        elif not required.issubset(set(rows[0].keys())):
            bad.append("CSV 缺列：" + "、".join(sorted(required - set(rows[0].keys()))))
        hrows = (hm.get("history") or {}).get(label) or []
        hist_by_date = {str(r.get("date")): r for r in hrows if isinstance(r, dict)}
        dates: list[str] = []
        bps_by_date: dict[str, list[int]] = {}
        cnt_by_date: dict[str, list[int]] = {}
        for i, row in enumerate(rows, start=1):
            d = str(row.get("日期") or "")
            dates.append(d)
            denom = _dist_int(row.get("计入指数数"))
            counts = [_dist_int(row.get(col)) for col in _DIST_COUNT_COLS]
            bps = [_dist_pct_bps(row.get(z + "占比")) for z in _DIST_ZONES]
            if denom is None or denom <= 0:
                bad.append(f"{d or i} 分母非正整数")
                continue
            if any(c is None for c in counts):
                bad.append(f"{d or i} 五区原始只数不是非负整数")
                continue
            ints = [int(c) for c in counts]
            if sum(ints) != denom:
                bad.append(f"{d} 只数之和 {sum(ints)} != 分母 {denom}")
            if new_mode:
                area_cols = ("A股只数", "港股只数", "美股只数")
                area_vals = [ _dist_int(row.get(c)) for c in area_cols]
                if any(v is None for v in area_vals):
                    bad.append(f"{d} 缺A/港/美贡献只数列或不是非负整数")
                else:
                    area_nums = [int(v) for v in area_vals]
                    if sum(area_nums) != denom:
                        bad.append(f"{d} A/港/美贡献之和 {sum(area_nums)} != 分母 {denom}")
                    expected_areas = [a for a, v in zip(("cn", "hk", "us"), area_nums) if v > 0]
                    exp_text = "、".join({"cn": "A股", "hk": "港股", "us": "美股"}[a]
                                        for a in expected_areas) or "—"
                    if (row.get("参与市场") or "") != exp_text:
                        bad.append(f"{d} 参与市场列 {row.get('参与市场')!r} != {exp_text!r}")
                    all_three = len(expected_areas) == 3
                    if (row.get("三市场齐全") or "") != ("是" if all_three else "否"):
                        bad.append(f"{d} 三市场齐全列与贡献只数不一致")
                    if (row.get("部分市场") or "") != ("否" if all_three else "是"):
                        bad.append(f"{d} 部分市场列与贡献只数不一致")
                    a_h_two = area_nums[0] > 0 and area_nums[1] > 0
                    if (row.get("A_H共同日") or "") != ("是" if a_h_two else "否"):
                        bad.append(f"{d} A_H共同日列 {row.get('A_H共同日')!r} 与A/港贡献不一致")
                    _hist0 = hist_by_date.get(d) or {}
                    if "both_markets_open" in _hist0:
                        both_open = bool(_hist0.get("both_markets_open"))
                    else:
                        import valuation_window as _vw_chk
                        both_open = (_vw_chk.market_open("cn", d) is True
                                     and _vw_chk.market_open("hk", d) is True)
                    exp_main = ("是" if (stats_by.get(label) and d <= stats_by[label]
                                         and a_h_two and both_open)
                                else "否")
                    if (row.get("纳入默认图") or "") != exp_main:
                        bad.append(f"{d} 纳入默认图列 {row.get('纳入默认图')!r} != {exp_main!r}")
                    if exp_main == "是":
                        exp_relation = "默认图"
                    elif not stats_by.get(label):
                        exp_relation = "未纳入默认图（无统计日）"
                    elif d > stats_by[label]:
                        exp_relation = "统计日之后"
                    else:
                        exp_relation = ("未纳入默认图（A/H市场休市）" if not both_open
                                        else "未纳入默认图（A/H缺一，部分市场）")
                    if (row.get("默认图归类") or "") != exp_relation:
                        bad.append(f"{d} 默认图归类列 {row.get('默认图归类')!r} != {exp_relation!r}")
                    hist0 = hist_by_date.get(d)
                    if hist0 is not None and isinstance(hist0.get("area_counts"), Mapping):
                        if {str(k): v for k, v in hist0["area_counts"].items()} != {
                                "cn": area_nums[0], "hk": area_nums[1], "us": area_nums[2]}:
                            bad.append(f"{d} A/港/美贡献与 history_manifest 不一致")
                    if exp_main == "否" and str(row.get("中位分位") or "").strip():
                        bad.append(f"{d} 未纳入默认图日期不应有中位分位（不得用过滤前全量序列）")
            if any(b is None for b in bps):
                bad.append(f"{d} 显示占比不是两位小数百分数")
                continue
            got_bps = [int(b) for b in bps]
            exp_bps = _dist_balance_bps(ints)
            if got_bps != exp_bps:
                bad.append(f"{d} 占比 {got_bps} != 最大余数配平 {exp_bps}")
            if sum(got_bps) != 10000:
                bad.append(f"{d} 显示合计 {sum(got_bps) / 100:.2f}% != 100.00%")
            hist = hist_by_date.get(d)
            if hist is None:
                bad.append(f"{d} 不在 history_manifest")
            else:
                if hist.get("zones") != ints or hist.get("denom") != denom:
                    bad.append(f"{d} 原始只数与 history_manifest 不一致")
            bps_by_date[d] = got_bps
            cnt_by_date[d] = ints
        if dates != list(hist_by_date.keys()):
            missing_hist = sorted(set(hist_by_date) - set(dates))
            extra_hist = sorted(set(dates) - set(hist_by_date))
            bad.append("CSV 日期与 history 非逐日一致"
                       + (f"；缺 {missing_hist[:3]}" if missing_hist else "")
                       + (f"；多 {extra_hist[:3]}" if extra_hist else ""))
        exp_ends = hm.get("end_by_metric") or {}
        if dates and dates[-1] != (exp_ends.get(label) or ""):
            bad.append(f"CSV 末日 {dates[-1]} != history.end_by_metric {exp_ends.get(label)}")
        csv_bps[label] = bps_by_date
        csv_counts[label] = cnt_by_date
        csv_dates[label] = dates
        csv_rows_all[label] = rows
        csv_errors[label] = bad
        add(f"distribution.csv.raw_counts.{label}", not bad,
            **({"bad": bad[:10]} if bad else {"rows": len(rows), "raw_columns": list(_DIST_COUNT_COLS)}))
        if new_mode:
            mbad: list[str] = []
            mraw = role_bytes(f"distribution/distribution_{label}_main.csv")
            if mraw is None:
                mbad.append("默认图CSV缺失")
                mrows: list[dict[str, str]] = []
            else:
                mrows = list(csv.DictReader(mraw.decode("utf-8-sig").splitlines()))
            mdates = [str(r.get("日期") or "") for r in mrows]
            def _hist_ah(d: str, _hist=hist_by_date) -> bool:
                h = _hist.get(d) or {}
                ac = h.get("area_counts") or {}
                return int(ac.get("cn") or 0) > 0 and int(ac.get("hk") or 0) > 0

            import valuation_window as _vw
            def _both_open(d: str) -> bool:
                h = hist_by_date.get(d) or {}
                if "both_markets_open" in h:
                    return bool(h.get("both_markets_open"))
                return (_vw.market_open("cn", d) is True
                        and _vw.market_open("hk", d) is True)

            exp_main_dates = ([d for d in dates
                               if stats_by.get(label) and d <= stats_by[label]
                               and _hist_ah(d) and _both_open(d)]
                              if stats_by.get(label) else [])
            if mdates != exp_main_dates:
                mbad.append(f"默认图CSV日期 {mdates[:3]}... 与统计日 {stats_by.get(label)!r} 推导不一致")
            for mr in mrows:
                d = str(mr.get("日期") or "")
                if d not in cnt_by_date:
                    mbad.append(f"{d} 默认图CSV行不在原始全量CSV")
                    continue
                if (_dist_int(mr.get("计入指数数")) != sum(cnt_by_date[d])
                        or [_dist_int(mr.get(c)) for c in _DIST_COUNT_COLS] != cnt_by_date[d]):
                    mbad.append(f"{d} 默认图CSV只数/分母与原始全量CSV不一致")
                if [_dist_pct_bps(mr.get(z + "占比")) for z in _DIST_ZONES] != bps_by_date.get(d):
                    mbad.append(f"{d} 默认图CSV占比与原始全量CSV不一致")
                if mr.get("纳入默认图") not in ("是", None, ""):
                    mbad.append(f"{d} 默认图CSV含未纳入默认图的行")
            main_dates[label] = exp_main_dates
            main_rows_all[label] = mrows
            add(f"distribution.csv.main.{label}", not mbad,
                **({"bad": mbad[:10]} if mbad else {"rows": len(mrows),
                                                     "stats_day": stats_by.get(label)}))

    # ---------------- HTML：chart-data、最新 KPI、五区原始只数明细
    try:
        mchart = re.search(
            r'<script[^>]*id=["\']chart-data["\'][^>]*>(.*?)</script>', dist_html, re.S)
        chart = json.loads(mchart.group(1)) if mchart else {}
    except Exception as exc:  # noqa: BLE001
        chart = {}
        add("distribution.html.chart_data", False, error=f"{type(exc).__name__}: {exc}")
    for label in ("PE", "PB", "PS"):
        if label not in csv_dates:
            add(f"distribution.html.display.{label}", False, error="CSV 不可用，无法对账")
            continue
        bad = []
        d = chart.get(label)
        if not isinstance(d, dict):
            bad.append("缺 chart-data")
        else:
            dates = list(d.get("dates") or [])
            denoms = list(d.get("denom") or [])
            counts_rows = d.get("counts") or []
            bands = d.get("bands") or []
            exp_chart_dates = (main_dates.get(label, []) if new_mode else csv_dates[label])
            if dates != exp_chart_dates:
                bad.append("chart-data dates 与默认图CSV不一致")
            if len(dates) != len(denoms) or len(dates) != len(counts_rows):
                bad.append("chart-data 数组长度不一致")
            if not isinstance(bands, list) or len(bands) != 5 or any(
                    not isinstance(b, list) or len(b) != len(dates) for b in bands):
                bad.append("chart-data bands 形状非法")
                bands = []
            for i, day in enumerate(dates):
                cnt = csv_counts[label].get(day)
                bps = csv_bps[label].get(day)
                if _dist_int(denoms[i]) != sum(cnt or []):
                    bad.append(f"{day} HTML 分母与 CSV 原始只数不一致")
                got_cnt = counts_rows[i] if i < len(counts_rows) else None
                if (not isinstance(got_cnt, list) or len(got_cnt) != 5
                        or any(not isinstance(x, int) or isinstance(x, bool) for x in got_cnt)
                        or got_cnt != cnt):
                    bad.append(f"{day} HTML 五区原始只数与 CSV 不一致")
                    continue
                try:
                    html_bps = [_dist_pct_bps(b[i]) for b in bands] if bands else []
                except (IndexError, TypeError):
                    html_bps = []
                if html_bps != bps:
                    bad.append(f"{day} HTML 图占比与 CSV 配平值不一致")
                if html_bps and sum(x for x in html_bps if x is not None) != 10000:
                    bad.append(f"{day} HTML 图显示合计非 100.00%")
            mp_arr = d.get("median_pct") or []
            if len(mp_arr) != len(dates):
                bad.append("chart-data median_pct 数组长度不一致")
            else:
                m_by_date = {str(r.get("日期")): r for r in (main_rows_all.get(label) or [])}
                for i, day in enumerate(dates):
                    csv_mp_raw = str((m_by_date.get(day) or {}).get("中位分位") or "").strip()
                    csv_mp = float(csv_mp_raw) if csv_mp_raw else None
                    html_mp = mp_arr[i]
                    if csv_mp is None:
                        if html_mp is not None:
                            bad.append(f"{day} HTML 中位分位应为空却为 {html_mp!r}")
                    elif html_mp is None or abs(float(html_mp) - csv_mp) > 1e-7:
                        bad.append(f"{day} HTML 中位分位 {html_mp!r} != 默认图CSV {csv_mp!r}")
            if new_mode:
                if "tail" in d:
                    bad.append("chart-data 仍含 tail（用户可见报告不得带统计日之后数据）")
                if stats_by.get(label):
                    allowed = set(main_dates.get(label, []))
                    for x in dates:
                        if x not in allowed:
                            bad.append(f"{x} 不在默认图有效日期序列")
                            break
        # 最新 KPI 与可展开原始只数必须直接来自同一行。
        ms = re.search(
            rf'<section[^>]*id=["\']{label.lower()}["\'][^>]*>(.*?)</section>',
            dist_html, re.S)
        sec = ms.group(1) if ms else ""
        if new_mode:
            last_csv = main_rows_all[label][-1] if main_rows_all.get(label) else {}
        else:
            last_csv = csv_rows_all[label][-1] if csv_rows_all[label] else {}
        last_day = str(last_csv.get("日期") or "")
        exp_kpi = [_dist_pct_bps(last_csv.get(z + "占比")) for z in _DIST_ZONES]
        got_kpi = [_dist_pct_bps(v) for _, v in re.findall(
            r'<span\s+data-kpi-zone="([^"]+)"[^>]*>([^<]+)</span>', sec)]
        kpi_zones = [z for z, _ in re.findall(
            r'<span\s+data-kpi-zone="([^"]+)"[^>]*>([^<]+)</span>', sec)]
        if new_mode and not main_rows_all.get(label):
            if ms:
                bad.append("该指标无A股+港股共同有效日，仍渲染指标区块")
            if kpi_zones:
                bad.append("无默认图行却出现KPI（不得以统计日之后/旧值冒充默认图）")
        elif kpi_zones != list(_DIST_ZONES) or got_kpi != exp_kpi:
            bad.append("HTML 顶部汇总与默认图CSV配平值不一致")
        dm = re.search(r'data-kpi-denom="(\d+)"', sec)
        last_cnt = csv_counts[label].get(last_day, [])
        if not (new_mode and not main_rows_all.get(label)):
            if new_mode:
                if len(re.findall(r'<div class="kpi(?: kpi--denom)?">', sec)) != 6:
                    bad.append("KPI 不是六格（五区+计入指数）")
                if ".kpis .kpi{display:flex!important;flex-direction:row!important;align-items:baseline!important;" not in dist_html:
                    bad.append("KPI 不是标签+数值同一行（缺 inline row CSS）")
                if ".kpis{display:grid!important;grid-template-columns:repeat(6,minmax(0,1fr))!important;" not in dist_html:
                    bad.append("KPI 桌面不是六列一行 grid")
                if "font-size:16px!important" not in dist_html:
                    bad.append("KPI 百分比未使用缩小字号")
            if not dm or int(dm.group(1)) != sum(last_cnt):
                bad.append("HTML 默认图分母与 CSV 原始只数不一致")
            if (f'id="den-live-{label}"' not in sec
                    or f'id="den-{label}"' not in sec
                    or 'class="canvas-box chart-denom"' not in sec):
                bad.append(f"HTML 缺少 {label} 分母只数联动图（denom live/canvas）")
            if any(x in sec for x in ("data-raw-zone", "data-raw-denom", "raw-counts",
                                       "五区原始只数")):
                bad.append("HTML 仍显示原始只数面板（用户要求只删原始只数面板；分母联动图保留）")
        add(f"distribution.html.display.{label}", not bad,
            **({"bad": bad[:10]} if bad else {"latest": last_day, "majority_tie_order": "ZONES"}))

    # ---------------- Markdown：方法说明、最近120日原始只数与配平显示
    md_raw = role_bytes("distribution/report.md")
    md = md_raw.decode("utf-8", errors="replace") if md_raw is not None else ""
    tables = _dist_md_tables(md)
    for label in ("PE", "PB", "PS"):
        if label not in csv_dates:
            add(f"distribution.md.display.{label}", False, error="CSV 不可用，无法对账")
            continue
        bad = []
        tab = tables.get(label)
        if new_mode and not main_rows_all.get(label):
            if tab:
                bad.append("该指标无A股+港股共同有效日，仍输出 Markdown 区块")
            add(f"distribution.md.display.{label}", not bad,
                **({"bad": bad[:10]} if bad else {"skipped": True}))
            continue
        if not tab:
            bad.append("缺 Markdown 表")
        else:
            if tuple(tab["header"]) != _DIST_MD_HEADER:
                bad.append("Markdown 表头缺五区原始只数列")
            rows_md = tab["rows"]
            exp_dates = (main_dates.get(label, []) if new_mode else csv_dates[label])[-120:]
            got_dates = [r[0] if r else "" for r in rows_md]
            if got_dates != exp_dates:
                bad.append("Markdown 表日期不是 CSV 最近120日")
            for cells in rows_md:
                if len(cells) != 13:
                    bad.append("Markdown 行列数不为13")
                    continue
                day = cells[0]
                csv_denom = sum(csv_counts[label].get(day, []))
                try:
                    mdbps = [_dist_pct_bps(x) for x in cells[1:6]]
                    mdcnt = [int(x) for x in cells[6:11]]
                    mdden = int(cells[11])
                except ValueError:
                    bad.append(f"{day} Markdown 数值非法")
                    continue
                if mdbps != csv_bps[label].get(day):
                    bad.append(f"{day} Markdown 配平占比与 CSV 不一致")
                if mdcnt != csv_counts[label].get(day) or mdden != csv_denom:
                    bad.append(f"{day} Markdown 原始只数/分母与 CSV 不一致")
        add(f"distribution.md.display.{label}", not bad,
            **({"bad": bad[:10]} if bad else {"rows": len(tab["rows"]) if tab else 0}))

    # ---------------- 用户可见报告不得再塞入口径/完整性大段（保留在代码/内部文档）
    mm = re.search(
        r'<section[^>]*class="[^"]*method-note[^"]*"[^>]*>(.*?)</section>',
        dist_html, re.S)
    html_method = _dist_clean_text(mm.group(1)) if mm else ""
    md_method = md.split("## PE-TTM", 1)[0]
    method_bad = []
    if mm:
        method_bad.append("HTML 仍含“口径”方法说明块")
    if "## 口径" in md:
        method_bad.append("Markdown 仍含“## 口径”方法说明")
    if "完整性：成功取数" in dist_html or "完整性：成功取数" in md:
        method_bad.append("HTML/MD 仍含“完整性：成功取数…”整段")
    if "生命周期口径" in dist_html or "生命周期口径" in md:
        method_bad.append("HTML/MD 仍含“生命周期口径…”整段")
    for i, note in enumerate(_DIST_METHOD_NOTES, start=1):
        norm_note = re.sub(r"\s+", " ", note).strip()
        if norm_note in html_method:
            method_bad.append(f"HTML 仍含方法说明第{i}条")
        if norm_note in md_method:
            method_bad.append(f"MD 仍含方法说明第{i}条")
    for term in ("口径", "完整性", "生命周期", "主统计段", "主统计日", "主KPI",
                 "尾部观察段", "非主统计", "主统计截止日", "指标最新计票日",
                 "专家提醒", "注：", "说明：", "提示："):
        if term in dist_html or term in md:
            method_bad.append(f"用户可见HTML/MD仍含禁用文字：{term}")
    add("distribution.method.removed_from_report", not method_bad,
        **({"bad": method_bad[:10]} if method_bad else {
            "notes": len(_DIST_METHOD_NOTES),
            "html_absent": True, "markdown_absent": True,
            "scope": "method notes kept in code/internal docs; not required in user report",
        }))

    if new_mode:
        block_bad: list[str] = []
        for label in ("PE", "PB", "PS"):
            if f'class="tail-fold" data-metric="{label}"' in dist_html:
                block_bad.append(f"{label} 仍含统计日之后旧区块")
            if f'class="partial-history-fold" data-metric="{label}"' in dist_html:
                block_bad.append(f"{label} 仍含非共同日区块")
        for term in ("tail-fold", "partial-history-fold"):
            if term in md:
                block_bad.append(f"Markdown 仍含{term}")
        add("distribution.hidden_blocks_absent", not block_bad,
            **({"bad": block_bad[:10]} if block_bad else {"hidden_blocks": 0}))

    # 用户最终要求：tooltip 保留并数（日期分母、五区占比后只数、中位数/中位分位），
    # 只重做版式（紧凑横向、等宽数字、窄屏不溢出）；不显示市场只数（若有）。
    mt = re.search(r"function showTip\(.*?function axisLineX", dist_html, re.S)
    tiptext = mt.group(0) if mt else ""
    tip_bad = []
    for need in ("d.dates[i]", "d.denom[i]", "d.bands.map", "d.median", "d.median_pct",
                 "const cnt=", "tip-n", "tip-grid"):
        if need not in tiptext:
            tip_bad.append("tooltip 缺少必要内容 " + need)
    for no in ("area_counts", "市场只数"):
        if no in tiptext:
            tip_bad.append("tooltip 仍含 " + no)
    for css_decl in ("width:max-content", "max-width:calc(100vw - 24px)",
                     "display:grid;grid-template-columns:1fr 1fr",
                     "gap:4px 14px", "grid-column:1/-1",
                     "font-variant-numeric:tabular-nums"):
        if css_decl not in dist_html:
            tip_bad.append("tooltip 版式缺少 " + css_decl)
    for old_css in ("display:flex;flex-wrap:wrap", "gap:3px 10px"):
        if old_css in dist_html:
            tip_bad.append("tooltip 仍含旧的随宽度换行布局 " + old_css)
    add("distribution.tooltip.clean", not tip_bad,
        **({"bad": tip_bad[:10]} if tip_bad else {"tooltip": "date+denom/bands+counts/median"}))
    return checks


def run(root: pathlib.Path, out: pathlib.Path, manifest: dict[str, Any],
        blobs: dict[str, bytes], results: dict[str, Any],
        embedded_texts: dict[str, str] | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    root, out = pathlib.Path(root), pathlib.Path(out)
    checks: list[dict[str, Any]] = []
    coverage: dict[str, Any] = {}
    rows = results.get("rows") or []

    # ---------------- 1) 最新分位独立 rank（全部有 current_pcts 的行）
    pct_bad: list[str] = []
    uncovered_pct: list[str] = []
    pct_required = 0
    pct_covered = 0
    pct_ev: dict[str, Any] = {}
    ev_role = _role_path(manifest, "screen/oracle_inputs.json.gz")
    ev_rel = str(next((a.get("path") for a in manifest.get("artifacts") or []
                       if a.get("role") == "screen/oracle_inputs.json.gz"), ""))
    try:
        raw = blobs.get(ev_rel)
        if raw is None and ev_role:
            raw = (root / ev_rel).read_bytes()
        pct_ev = json.loads(gzip.decompress(raw or b"").decode("utf-8"))
        if pct_ev.get("schema") != "iia-screen-oracle-inputs/1":
            pct_bad.append("oracle_inputs schema 非法")
    except Exception as exc:  # noqa: BLE001
        pct_bad.append(f"oracle_inputs 不可读：{type(exc).__name__}")
    series_map = pct_ev.get("series") if isinstance(pct_ev.get("series"), dict) else {}
    for row in rows:
        cp = row.get("current_pcts")
        if not isinstance(cp, dict) or not any(v is not None for v in cp.values()):
            continue
        key = f"{row.get('area')}:{row.get('code')}"
        for metric, reported in cp.items():
            if reported is None:
                continue
            pct_required += 1
            ev = series_map.get(key) or {}
            vals = (ev.get("series") or {}).get(metric) if isinstance(ev, dict) else None
            if not isinstance(vals, list) or not vals:
                uncovered_pct.append(f"{key}:{metric}:missing_series")
                continue
            try:
                expected = AO.latest_valuation_percentile_missing(vals)
            except Exception as exc:  # noqa: BLE001
                pct_bad.append(f"{key}:{metric}:{type(exc).__name__}")
                continue
            if expected is None:
                pct_bad.append(f"{key}:{metric}:oracle_none")
                continue
            if not AO.close_enough(expected, float(reported), abs_tol=1e-9, rel_tol=0.0):
                pct_bad.append(f"{key}:{metric}:{reported!r}!={expected!r}")
                continue
            # 最新绝对值也应等于序列最后一个非缺失观测
            last_val = next((v for v in reversed(vals) if v is not None), None)
            cv = (row.get("current_values") or {}).get(metric)
            if cv is not None and last_val is not None and not AO.close_enough(
                    float(cv), float(last_val), abs_tol=1e-9, rel_tol=0.0):
                pct_bad.append(f"{key}:{metric}:current_value {cv!r}!={last_val!r}")
                continue
            pct_covered += 1
    coverage["percentile"] = {"required": pct_required, "covered": pct_covered,
                              "uncovered": uncovered_pct[:50],
                              "uncovered_count": len(uncovered_pct)}
    _check(checks, "oracle.percentile",
           not pct_bad and not uncovered_pct,
           **({"bad": pct_bad[:20], "uncovered": uncovered_pct[:20]}
              if (pct_bad or uncovered_pct) else {}))

    # ---------------- 2) C5 全量真值表 + 证据链
    c5_bad: list[str] = []
    uncovered_c5: list[str] = []
    c5_required = 0
    c5_covered = 0
    c5_na: list[str] = []
    for row in rows:
        key = f"{row.get('area')}:{row.get('code')}"
        c6 = row.get("c6")
        status = row.get("status")
        fail_reason = str(row.get("fail_reason") or "")
        has_c6 = isinstance(c6, dict) and bool(c6)
        c5_applicable = has_c6 or status == "selected" or (
            status == "unjudged" and ("c5" in fail_reason or "财务" in fail_reason))
        if not c5_applicable:
            if status == "unjudged":
                c5_na.append(f"{key}:{fail_reason or 'before_c5'}")
            continue
        c5_required += 1
        if not has_c6:
            uncovered_c5.append(f"{key}:no_c6")
            continue
        try:
            issues = _c5_evidence_issues(row, c6)
            expected = AO.evaluate_c5_from_evidence(c6)
            if expected.status != c6.get("status") or expected.reason != c6.get("reason"):
                issues.append(f"oracle={expected.status}/{expected.reason} "
                              f"!= prod={c6.get('status')}/{c6.get('reason')}")
            # 生产行终态与 c6 一致（selected 必须 pass；c5 否决/资料不全映射正确）
            if status == "selected" and c6.get("status") != "pass":
                issues.append("selected 行 c6 不是 pass")
            if c6.get("status") == "rejected" and status != "rejected":
                issues.append("c6 rejected 但行不是 rejected")
            if c6.get("status") == "unjudged" and status not in ("unjudged", "rejected"):
                issues.append("c6 unjudged 但行被选中")
            if issues:
                c5_bad.append(f"{key}: " + "；".join(issues))
            else:
                c5_covered += 1
        except Exception as exc:  # noqa: BLE001
            c5_bad.append(f"{key}:{type(exc).__name__}:{exc}")
    coverage["c5"] = {"required": c5_required, "covered": c5_covered,
                      "uncovered": uncovered_c5[:50], "uncovered_count": len(uncovered_c5),
                      "not_applicable_before_c5": c5_na[:50]}
    _check(checks, "oracle.c5",
           not c5_bad and not uncovered_c5,
           **({"bad": c5_bad[:20], "uncovered": uncovered_c5[:20]} if (c5_bad or uncovered_c5) else {}))

    # ---------------- 3) ETF 全量候选/阈值/最大/tie/threat/终态
    etf_bad: list[str] = []
    uncovered_etf: list[str] = []
    etf_required = 0
    etf_covered = 0
    for row in rows:
        key = f"{row.get('area')}:{row.get('code')}"
        etfs = row.get("etfs") or []
        dec_prod = row.get("etf_decision")
        if not etfs and not dec_prod:
            continue
        etf_required += 1
        if not etfs or not isinstance(dec_prod, dict):
            uncovered_etf.append(f"{key}:no_candidates_or_decision")
            continue
        try:
            ev_rows = []
            stopped_rows = []
            for x in etfs:
                raw_v = x.get("shares_raw_text")
                if raw_v is None:
                    raw_v = x.get("shares_raw_value")
                    if isinstance(raw_v, float):
                        raw_v = str(raw_v)
                nav_v = x.get("nav_raw_value")
                if nav_v is None:
                    nav_v = x.get("nav")
                    if isinstance(nav_v, float):
                        nav_v = str(nav_v)
                if x.get("pruned") is True or x.get("verification_state") == "not_evaluated":
                    # 提前停止深查的候选不送 oracle 分类；其“同口径同日严格更小”
                    # 证据在下方单独核验，不混入合格/不合格。
                    stopped_rows.append((x, raw_v, nav_v))
                    continue
                ev_row = {
                    "code": str(x.get("code") or ""),
                    "raw_wan": raw_v,
                    "nav": nav_v,
                    "other_checks": x.get("oracle_other_checks") or (
                        "unknown" if not (x.get("data_fresh") is True
                                          and not str(x.get("fresh_reason") or "").strip()
                                          and str(x.get("trade_date") or "").strip()
                                          and str(x.get("nav_date") or "").strip()
                                          and str(x.get("shares_date") or "").strip())
                        else "fail" if str(x.get("tier") or "") in ("L1", "L2")
                        else "pass" if str(x.get("tier") or "") in ("L3", "L4")
                        else "unknown"),
                }
                ev_row.update(_etf_ev_tie(x))
                ev_rows.append(ev_row)
            _list_ok = dec_prod.get("list_confirmed", True) is not False
            dec = AO.evaluate_etf_from_evidence(ev_rows, list_confirmed=_list_ok)
            issues = []
            if dec_prod.get("status") != dec.status:
                issues.append(f"status {dec_prod.get('status')} != {dec.status}")
            if dec.status == CO.STATUS_PASS:
                if str(dec_prod.get("selected_code")) != str(dec.selected_code):
                    issues.append(f"selected_code {dec_prod.get('selected_code')} != {dec.selected_code}")
                _proven_expected = bool(dec.size_max_proven)
                if bool(dec_prod.get("size_max_proven")) != _proven_expected:
                    issues.append("size_max_proven 不一致")
                if str((row.get("etf") or {}).get("code") or "") != str(dec.selected_code):
                    issues.append("row.etf.code 不是 oracle 最大合格候选")
                if bool(row.get("size_max_proven")) != _proven_expected:
                    issues.append("row.size_max_proven 不一致")
                if row.get("status") == "selected":
                    try:
                        prod_size = Decimal(str((row.get("etf") or {}).get("size_yuan")))
                        if prod_size != dec.size_yuan:
                            issues.append(f"selected size_yuan {prod_size} != oracle {dec.size_yuan}")
                    except (InvalidOperation, TypeError):
                        issues.append("selected size_yuan 非法")
            elif dec.status == CO.STATUS_UNJUDGED:
                if dec.reason == CO.ETF_UNJUDGED_LIST_UNCONFIRMED:
                    if dec_prod.get("reason") != CO.ETF_UNJUDGED_LIST_UNCONFIRMED:
                        issues.append(
                            f"oracle list_unconfirmed 但生产 reason={dec_prod.get('reason')}")
                elif dec_prod.get("reason") not in (
                        "etf_data_incomplete", "etf_price_stale", "tracking_degraded"):
                    # 只有生产明确的资料不全 reason 可映射
                    if row.get("status") != "selected":
                        issues.append(f"oracle unjudged 但生产 reason={dec_prod.get('reason')}")
            # 每个候选的冻结分类必须等于 oracle 分类
            q, u, d = set(dec.qualified_codes), set(dec.unknown_codes), set(dec.disqualified_codes)
            _pruned = [
                x for x in etfs
                if x.get("pruned") is True or x.get("verification_state") == "not_evaluated"
            ]
            for x in _pruned:
                code = str(x.get("code") or "")
                if x.get("pruned") is not True:
                    issues.append(f"{code} 仅标 not_evaluated 但缺少 pruned=True")
                if x.get("not_evaluated") is not True:
                    issues.append(f"{code} 提前停止深查缺少 not_evaluated=True")
                if x.get("verification_state") != "not_evaluated":
                    issues.append(f"{code} 提前停止深查但 verification_state 非 not_evaluated")
                if x.get("verification_reason") != _ETF_PRUNED_TEXT:
                    issues.append(f"{code} 提前停止深查的对外说明不是统一短句")
                if x.get("verification_label") != _ETF_PRUNED_TEXT:
                    issues.append(f"{code} 提前停止深查的对外标签不是统一短句")
                if _list_ok is not True:
                    issues.append(f"{code} 名单未完全确认却提前停止深查")
                _raw = next((r for c, r, _n in stopped_rows if c is x), None)
                _nav = next((n for c, _r, n in stopped_rows if c is x), None)
                try:
                    _psz = CO.etf_size_yuan(_raw, _nav)
                except (TypeError, ValueError):
                    _psz = None
                if _psz is None:
                    issues.append(f"{code} 提前停止深查但原始份额/净值无法复算规模")
                elif _etf_dec(x.get("size_yuan")) != _psz:
                    issues.append(f"{code} 提前停止深查的 size_yuan 与原始复算不符")
                if dec.status != CO.STATUS_PASS or dec.size_yuan is None:
                    issues.append(f"{code} 提前停止深查但 oracle 未选出合格最优")
                else:
                    if _psz is not None and _psz >= dec.size_yuan:
                        issues.append(f"{code} 提前停止深查但未舍入规模未严格小于合格最优")
                    _best = next((b for b in etfs if str(b.get("code") or "") == str(dec.selected_code)), None)
                    if not isinstance(_best, dict):
                        issues.append(f"{code} 找不到已选最优候选用于核对同口径同日证据")
                    else:
                        for _f in ("shares_date", "nav_date"):
                            _xc = str(x.get(_f) or "")[:10]
                            _bc = str(_best.get(_f) or "")[:10]
                            if not (_xc and _xc == _bc):
                                issues.append(f"{code} 与已选最优 {_f} 非同一实际日期")
                        _basis = x.get("prune_basis")
                        if not isinstance(_basis, dict):
                            issues.append(f"{code} 缺少 prune_basis 同口径同日证据")
                        else:
                            if _basis.get("reason") != "same_caliber_dates_size_strictly_smaller_than_qualified_best":
                                issues.append(f"{code} prune_basis.reason 非法")
                            if str(_basis.get("best_code") or "") != str(dec.selected_code):
                                issues.append(f"{code} prune_basis.best_code 非已选最优")
                            if _etf_dec(_basis.get("best_size_yuan")) != dec.size_yuan:
                                issues.append(f"{code} prune_basis.best_size_yuan 与已选规模不符")
                            if _etf_dec(_basis.get("candidate_size_yuan")) != _psz:
                                issues.append(f"{code} prune_basis.candidate_size_yuan 与候选规模不符")
                            for _side, _obj in (("candidate", x), ("best", _best)):
                                for _f in ("shares_date", "nav_date"):
                                    if str(_basis.get(f"{_side}_{_f}") or "")[:10] != str(_obj.get(_f) or "")[:10]:
                                        issues.append(f"{code} prune_basis.{_side}_{_f} 与冻结字段不符")
            if isinstance(dec_prod.get("pruned_candidates"), list):
                want_p = sorted(str(x.get("code") or "") for x in _pruned)
                got_p = sorted(str(v) for v in (dec_prod.get("pruned_candidates") or []))
                if got_p != want_p:
                    issues.append(f"pruned_candidates {got_p} != {want_p}")
            for x in etfs:
                code = str(x.get("code") or "")
                if x.get("pruned") is True or x.get("verification_state") == "not_evaluated":
                    continue
                want = "qualified" if code in q else "unknown" if code in u else "disqualified" if code in d else "?"
                if str(x.get("verification_state") or "") != want:
                    issues.append(f"{code} verification_state {x.get('verification_state')} != {want}")
            # 终态一致性（仅在本行确实由 ETF 决策否决/资料不全时）
            if row.get("status") == "rejected" and (
                    str(row.get("fail_reason") or "") in (
                        "size_below_2yi", "etf_premium_over_5", "etf_not_tradable")
                    or str(row.get("fail_reason_code") or "") in (
                        "etf_terminated_liquidated", "etf_liquidated")):
                if dec.status != CO.STATUS_REJECT:
                    issues.append(f"ETF 否决行 oracle={dec.status}")
            if row.get("status") == "unjudged" and (
                    str(row.get("fail_reason") or "").startswith(
                        ("etf_", "ETF", "size_fetch_failed"))
                    or str(row.get("fail_reason_code") or "") in (
                        "etf_data_incomplete", "etf_price_stale",
                        "tracking_degraded", "size_fetch_failed", "list_unconfirmed")):
                if dec.status not in (CO.STATUS_UNJUDGED,):
                    issues.append(f"ETF 资料不全行 oracle={dec.status}")
            if row.get("status") == "selected" and dec.status != CO.STATUS_PASS:
                issues.append(f"入选行 oracle ETF={dec.status}")
            if issues:
                etf_bad.append(f"{key}: " + "；".join(issues))
            else:
                etf_covered += 1
        except Exception as exc:  # noqa: BLE001
            etf_bad.append(f"{key}:{type(exc).__name__}:{exc}")
    coverage["etf"] = {"required": etf_required, "covered": etf_covered,
                       "uncovered": uncovered_etf[:50], "uncovered_count": len(uncovered_etf)}
    _check(checks, "oracle.etf",
           not etf_bad and not uncovered_etf,
           **({"bad": etf_bad[:20], "uncovered": uncovered_etf[:20]}
             if (etf_bad or uncovered_etf) else {}))

    # ---------------- 4) v460 P1a：全历史分位逐点独立复算 ----------------
    hist_bad: list[str] = []
    hist_required_series = 0
    hist_covered_series = 0
    hist_required_points = 0
    hist_covered_points = 0
    hist_rel = str(next((a.get("path") for a in manifest.get("artifacts") or []
                         if a.get("role") == "screen/history_percentiles_full.json.gz"), ""))
    prod_hist: dict[str, Any] = {}
    try:
        hraw = blobs.get(hist_rel)
        if hraw is None and hist_rel:
            hraw = (root / hist_rel).read_bytes()
        hobj = json.loads(gzip.decompress(hraw or b"").decode("utf-8"))
        if hobj.get("schema") != "iia-screen-history-percentiles/1":
            hist_bad.append("history_percentiles schema 非法")
        prod_hist = hobj.get("series") if isinstance(hobj.get("series"), dict) else {}
    except Exception as exc:  # noqa: BLE001
        hist_bad.append(f"history_percentiles 不可读：{type(exc).__name__}")
    for key in sorted(series_map):
        ev = series_map.get(key) or {}
        for metric, vals in sorted((ev.get("series") or {}).items()):
            if not isinstance(vals, list) or not vals:
                continue
            hist_required_series += 1
            hist_required_points += len(vals)
            prod_vals = (prod_hist.get(key) or {}).get(metric)
            if not isinstance(prod_vals, list):
                hist_bad.append(f"{key}:{metric}:missing_history")
                continue
            try:
                expected_hist = AO.full_valuation_percentiles_missing(vals)
            except Exception as exc:  # noqa: BLE001
                hist_bad.append(f"{key}:{metric}:{type(exc).__name__}")
                continue
            if len(prod_vals) != len(expected_hist):
                hist_bad.append(f"{key}:{metric}:len {len(prod_vals)}!={len(expected_hist)}")
                continue
            mismatch_at: int | None = None
            for i, (a, b) in enumerate(zip(prod_vals, expected_hist)):
                if a is None or b is None:
                    if (a is None) != (b is None):
                        mismatch_at = i
                        break
                elif not AO.close_enough(float(a), float(b), abs_tol=1e-9, rel_tol=0.0):
                    mismatch_at = i
                    break
            if mismatch_at is not None:
                hist_bad.append(f"{key}:{metric}:point[{mismatch_at}] mismatch")
                continue
            hist_covered_series += 1
            hist_covered_points += len(vals)
    coverage["history_percentile"] = {
        "required_series": hist_required_series, "covered_series": hist_covered_series,
        "required_points": hist_required_points, "covered_points": hist_covered_points,
        "uncovered_series": hist_required_series - hist_covered_series,
        "uncovered_points": hist_required_points - hist_covered_points,
        "scope": "valuation_expanding_percentile_history_only (PE/PB/PS); not a full P0 oracle for a_speed/C4/C5 parts/distribution",
    }
    _check(checks, "oracle.history_full",
           not hist_bad
           and hist_covered_series == hist_required_series
           and hist_covered_points == hist_required_points,
           **({"bad": hist_bad[:20]} if hist_bad else {}))

    # v464：把 P0 其余可独立复算字段纳入（ETF 全候选/全字段、C6 parts 派生自洽、
    # a_speed 独立公式、C4/C5 明细恒等式与 gate/信号日上界）。仍不把派生输入
    # 自洽冒充原始财务/原始收益 oracle；unsupported 如实公开。
    try:
        import audit_oracle_ext as AOX
        _claims = {}
        try:
            _cp = out / "claims.json"
            if _cp.is_file():
                _claims = json.loads(_cp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _claims = {}
        ext = AOX.evaluate_ext_oracles(results, _claims, oracle_inputs=pct_ev)
        for c in (ext.get("checks") or []):
            _check(checks, str(c.get("id") or "oracle.ext.unknown"), bool(c.get("ok")),
                   **({"bad": (c.get("bad") or [])[:20], "detail": c.get("detail")}
                      if not c.get("ok") else {}))
        coverage.update(ext.get("coverage") or {})
        coverage["ext_unsupported"] = ext.get("unsupported") or []
        coverage["ext_all_ok"] = bool(ext.get("ok"))
        # 历史全量 scope 只承诺 PE/PB/PS；其它 P0 由 ext 检查分别披露深度。
        coverage["history_percentile"]["scope"] = (
            "valuation_expanding_percentile_history_only (PE/PB/PS); "
            "other P0 fields covered by oracle.etf_full/oracle.c6_parts_derived/oracle.a_speed/oracle.c4_c5_details "
            "to the extent disclosed in coverage.ext_unsupported")
    except Exception as exc:  # noqa: BLE001
        _check(checks, "oracle.ext_available", False, error=f"{type(exc).__name__}: {exc}")

    # v464：分布全历史独立 oracle（冻结原始 PE/PB/PS 序列 → 独立复算五区/中位/中位分位）。
    # v470 B1：门禁版本取自已签 manifest.version；缺失/非法按最严上限，不因 VERSION
    # 文件被删除/损坏而跳过 oracle 与 C6 绑定检查。
    _ver = C.gate_version(manifest)
    if _ver >= 464:
        try:
            import distribution_oracle as DO
            _oi_role = next((a for a in (manifest.get("artifacts") or [])
                             if a.get("role") == "distribution/distribution_oracle_inputs.json.gz"), None)
            _hm_role = next((a for a in (manifest.get("artifacts") or [])
                             if a.get("role") == "distribution/history_manifest.json"), None)
            _nm_role = next((a for a in (manifest.get("artifacts") or [])
                             if a.get("role") == "distribution/number_manifest.json"), None)
            def _blob(ent):
                if not ent:
                    return None
                rel = str(ent.get("path") or "")
                b = blobs.get(rel)
                if b is None and rel and (root / rel).is_file():
                    b = (root / rel).read_bytes()
                return b
            _oi_raw = _blob(_oi_role)
            _hm_raw = _blob(_hm_role)
            _nm_raw = _blob(_nm_role)
            if _oi_raw is None or _hm_raw is None:
                _check(checks, "oracle.distribution.available", False,
                       error="distribution oracle inputs/history manifest missing")
            else:
                _oi = json.loads(gzip.decompress(_oi_raw).decode("utf-8"))
                _hm = json.loads(_hm_raw.decode("utf-8"))
                _nm = json.loads(_nm_raw.decode("utf-8")) if _nm_raw else None
                dres = DO.verify_distribution(_oi, _hm, _nm)
                for c in (dres.get("checks") or []):
                    _check(checks, "oracle." + str(c.get("id") or "distribution"),
                           bool(c.get("ok")),
                           **({k: v for k, v in c.items() if k not in ("id", "ok")}
                              if not c.get("ok") else {}))
                coverage["distribution_oracle"] = {
                    "ok": bool(dres.get("ok")),
                    "coverage": dres.get("coverage"),
                    "max_abs_diff": dres.get("max_abs_diff"),
                    "bad_count": dres.get("bad_count"),
                    "scope": "full-history distribution (1992+ all 557 indices, raw pre-percentile PE/PB/PS frozen)",
                }
                # 新口径的格式/显示/说明独立对账：仅完整分布清单存在时强制。
                if _nm is not None:
                    dist_html = (embedded_texts or {}).get("distribution", "")
                    fmt_checks = _audit_distribution_formats(dist_html, blobs, manifest)
                    checks.extend(fmt_checks)
                    coverage["distribution_format_audit"] = {
                        "checks": len(fmt_checks),
                        "ok": all(bool(c.get("ok")) for c in fmt_checks),
                    }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "oracle.distribution.available", False, error=f"{type(exc).__name__}: {exc}")
        # v464：C4/C5 收益与 C6 财务独立 oracle（冻结原始行情/费率/财务/缺口观测）。
        try:
            import audit_oracle_returns as AOR
            def _rblob(role_name: str):
                ent = next((a for a in (manifest.get("artifacts") or [])
                            if a.get("role") == role_name), None)
                if not ent:
                    return None
                rel = str(ent.get("path") or "")
                b = blobs.get(rel)
                if b is None and rel and (root / rel).is_file():
                    b = (root / rel).read_bytes()
                return json.loads(gzip.decompress(b).decode("utf-8")) if b else None
            _ret = _rblob("screen/return_oracle_inputs.json.gz")
            _c6i = _rblob("screen/c6_oracle_inputs.json.gz")
            if _ret is None or _c6i is None:
                _check(checks, "oracle.returns_fin.available", False,
                       error="return/c6 oracle inputs missing")
            else:
                _rin = {"return_oracle_inputs": _ret, "c6_oracle_inputs": _c6i}
                _rres = AOR.evaluate_returns_fin_oracles(results, _rin)
                for c in (_rres.get("checks") or []):
                    _check(checks, "oracle." + str(c.get("id") or "returns_fin"),
                           bool(c.get("ok")),
                           **({k: v for k, v in c.items() if k not in ("id", "ok")}
                              if not c.get("ok") else {}))
                coverage["returns_fin_oracle"] = {
                    "ok": all(bool(c.get("ok")) for c in (_rres.get("checks") or [])) if _rres.get("checks") else False,
                    "coverage": _rres.get("coverage"),
                    "unsupported": _rres.get("unsupported"),
                    "scope": "independent C4/C5 returns, a_speed, and C6 financial oracle from frozen raw inputs",
                }
                if _ver >= 465:
                    try:
                        _pr_ent = next((a for a in (manifest.get("artifacts") or [])
                                        if a.get("role") == "atlas/p1a_raw_receipts.json"), None)
                        _pr_ledger = None
                        if _pr_ent:
                            _rel = str(_pr_ent.get("path") or "")
                            _pb = blobs.get(_rel)
                            if _pb is None and _rel and (root / _rel).is_file():
                                _pb = (root / _rel).read_bytes()
                            if _pb:
                                _pr_ledger = json.loads(_pb.decode("utf-8"))
                        if not _pr_ledger:
                            _check(checks, "oracle.c6_p1a_raw_bind", False, error="p1a raw ledger missing")
                        else:
                            import p1a_raw_receipts as _PR
                            _tdir = _PR.resolve_archive_dir(root, _pr_ledger.get("archive_rel"))
                            _bind = AOR.bind_c6_to_p1a(_c6i, _pr_ledger, root=root, trace_dir=_tdir)
                            _bind_ok = bool(_bind.get("available") and _bind.get("ok"))
                            _check(checks, "oracle.c6_p1a_raw_bind", _bind_ok,
                                   **({"bad": (_bind.get("bad") or [])[:20],
                                       "detail": _bind.get("detail")} if not _bind_ok else {}))
                            coverage["c6_p1a_raw_binding"] = {
                                "available": bool(_bind.get("available")), "ok": bool(_bind.get("ok")),
                                "checked": _bind.get("checked"), "bound": _bind.get("bound"),
                                "skipped": _bind.get("skipped"), "detail": _bind.get("detail"),
                            }
                    except Exception as exc:  # noqa: BLE001
                        _check(checks, "oracle.c6_p1a_raw_bind", False, error=f"{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            _check(checks, "oracle.returns_fin.available", False, error=f"{type(exc).__name__}: {exc}")
    return checks, coverage
