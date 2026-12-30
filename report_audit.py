# -*- coding: utf-8 -*-
"""v446 独立审计/签发器：只读受审工件，全部通过后由本进程签发 seal。

与 v430 的差别（v3.0 §2/§3）：

* 生产器只写 `generation_manifest.json` 与工件；本进程不 import 任何生产计算/
  渲染/取数模块，只共享冻结契约与纯规则/oracle。
* 先对**同一批字节快照**执行全部强制检查，写规范（键排序）`audit_report.json`；
  全部通过才写 `seal.json.tmp` 并原子替换为 `seal.json`。
* 任一检查失败只写 `audit_failure.json`，不写含 pass 的 seal。
* 锚定不在本进程内完成（审计器无网络）；由发布/锚管理器读取 seal 后写入外部锚。
"""
from __future__ import annotations

import csv
import datetime as dt
import functools
import gzip
import hashlib
import html as _html
import io
import json
import pathlib
import re
import sys
import unicodedata
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any

import report_contract as C

_ETF_PRUNED_TEXT = "规模比已选ETF小，其他没查；不等于不合格。"
PUBLIC_SIZE_UNPROVEN_LABEL = "未证实为该指数规模最大的合格 ETF"
PUBLIC_WARNING_AUDIT_MIN_VERSION = 481
# v485：报告正文只允许对外口径；这些内部日期字段/完整性字样不得进入公开
# HTML、内嵌子报告、Markdown 或 CSV（results/seal/audit 内部保留不受此限）。
PUBLIC_FORBIDDEN_DATE_TOKENS: tuple[str, ...] = (
    "conservative_data_end_by_area",
    "raw_data_end_by_area",
    "latest_data_date_by_area",
    "data_end_by_area",
    "data_end_max_by_area",
    "data_end_max",
    "data_end",
    "完整性",
)
OFFICIAL_CALENDAR_HISTORY_MIN_VERSION = 482
OFFICIAL_CALENDAR_HISTORY_REQUIRED_YEARS = {
    "cn": tuple(range(1998, 2028)),
    # v486: 港股 1990–2027 全部生产来源为官方历史日历；正式年历原件完整
    # 的已核验年份仍是 2012–2013、2015–2027，其它年份只记 evidence_partial。
    "hk": (2012, 2013) + tuple(range(2015, 2028)),
}
# v486：正式年历原件不完整的港股年份（1990–2011、2014）仍如实标
# evidence_partial，但它们有官方日度实际交易记录（daily_open_days_verified）；
# 2012–2013、2015–2027 是完整正式年历（official_annual_schedule）。
OFFICIAL_CALENDAR_HISTORY_HK_PARTIAL_YEARS = tuple(range(1990, 2012)) + (2014,)
OFFICIAL_CALENDAR_HISTORY_HK_UNAVAILABLE_YEARS = ()
OFFICIAL_CALENDAR_HISTORY_HK_OFFICIAL_HISTORY_YEARS = tuple(range(1990, 2028))


def _check(checks: list[dict[str, Any]], cid: str, ok: bool, **extra: Any) -> bool:
    row: dict[str, Any] = {"id": cid, "ok": bool(ok)}
    row.update(extra)
    checks.append(row)
    return bool(ok)


def _embedded(html_text: str) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """独立解码合并页内嵌的两份子文档（只读字符串，不调用生产渲染器）。"""
    hashes: dict[str, str] = {}
    texts: dict[str, str] = {}
    errors: list[str] = []
    for role, script_id in C.EMBED_SCRIPTS.items():
        m = re.search(
            r'<script[^>]*id=["\']' + re.escape(script_id) + r'["\'][^>]*>(.*?)</script>',
            html_text, re.S)
        if not m:
            errors.append(f"缺少内嵌文档 {script_id}")
            continue
        try:
            sub = json.loads(m.group(1))
            if not isinstance(sub, str):
                raise ValueError("内嵌文档不是字符串")
            texts[role] = sub
            hashes[role] = C.sha256_text(sub)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"内嵌文档 {script_id} 解析失败：{type(exc).__name__}")
    return hashes, texts, errors


def audit_official_calendar_history(root: pathlib.Path) -> tuple[list[str], dict[str, Any]]:
    """独立复核历史官方开市证据，并核对 v486 后的生产日历与如实状态。

    只读取冻结/仓库内的官方证据包。v486 起港股 1990–2027 全部生产开市来源
    必须是 official history；任何可比年份的生产差异都必须为 0。正式年历原件
    不完整的港股年份继续如实标 evidence_partial，绝不冒充 official_verified；
    这些年份必须有 daily_open_days_verified=true；完整正式年历年份必须有
    evidence_basis=official_annual_schedule。pending/unavailable 年份集合为空。
    """
    import official_calendar_history as OCH

    evidence_dir = root / "official_evidence" / "calendar_history"
    result = OCH.verify_evidence(evidence_dir=evidence_dir)
    issues: list[str] = []
    if not result.get("ok"):
        issues.extend(f"evidence:{x}" for x in (result.get("errors") or ["unknown"]))
    report = result.get("report") or {}
    if not report:
        return issues or ["evidence:verification_report_missing"], {}
    verified = {
        area: {int(y) for y in (report.get("official_verified_years") or {}).get(area, [])}
        for area in ("cn", "hk")
    }
    for area, need in OFFICIAL_CALENDAR_HISTORY_REQUIRED_YEARS.items():
        missing = sorted(set(need) - verified.get(area, set()))
        if missing:
            issues.append(
                f"{area}: required official-verified years missing: {missing[:8]}"
            )
    if any((report.get("pending_hsi_repair_years") or {}).values()):
        issues.append(
            "pending_hsi_repair_years must be empty after the v486 production repair: "
            f"{report.get('pending_hsi_repair_years')}"
        )
    markets = report.get("markets") or {}
    partial: dict[str, list[int]] = {"cn": [], "hk": []}
    for area in ("cn", "hk"):
        years = ((markets.get(area) or {}).get("years") or {})
        for y, rec in years.items():
            status = str((rec or {}).get("status") or "")
            prod = (rec or {}).get("production") or {}
            comparable = bool(prod.get("comparable"))
            diff_count = prod.get("diff_count")
            if comparable and diff_count not in (0, None):
                issues.append(f"{area}:{y}: production_differs: {diff_count} day(s)")
            if status == "official_verified":
                continue
            if status == "evidence_partial":
                # 只允许港股证据缺口年份；且上面的逐日差异检查已要求生产=官方推导。
                if area == "hk":
                    partial[area].append(int(y))
                else:
                    issues.append(f"{area}:{y}: evidence_partial")
                continue
            issues.append(f"{area}:{y}: {status}")
    # v486：硬性核对“如实状态”与生产来源，防止只改元数据（把缺口年谎报为
    # official_verified，或把证据不完整年份谎报为完整）绕过证据审计。
    hk_years = ((markets.get("hk") or {}).get("years") or {})
    for y in OFFICIAL_CALENDAR_HISTORY_HK_PARTIAL_YEARS:
        rec = hk_years.get(str(y)) or {}
        if str(rec.get("status") or "") != "evidence_partial":
            issues.append(
                f"hk:{y}: expected evidence_partial for this frozen evidence bundle "
                f"(raw official gaps recorded), got {rec.get('status')!r}"
            )
    for y in OFFICIAL_CALENDAR_HISTORY_HK_OFFICIAL_HISTORY_YEARS:
        rec = hk_years.get(str(y)) or {}
        prod = rec.get("production") or {}
        sc = prod.get("source_counts") or {}
        days = prod.get("days_compared")
        if (prod.get("comparable") is not True or not sc
                or set(sc) != {"hk_official_history"}
                or sc.get("hk_official_history") != days):
            issues.append(
                f"hk:{y}: production must use hk_official_history for every compared day, "
                f"got {sc} (days_compared={days}, comparable={prod.get('comparable')})"
            )
    daily_record_years = set(OFFICIAL_CALENDAR_HISTORY_HK_PARTIAL_YEARS)
    for y in range(1990, 2028):
        rec = hk_years.get(str(y)) or {}
        if y in daily_record_years:
            if rec.get("evidence_basis") != "official_daily_record":
                issues.append(f"hk:{y}: expected evidence_basis=official_daily_record")
            if rec.get("daily_open_days_verified") is not True:
                issues.append(f"hk:{y}: missing daily_open_days_verified=true in evidence report")
        else:
            if rec.get("evidence_basis") != "official_annual_schedule":
                issues.append(f"hk:{y}: expected evidence_basis=official_annual_schedule")
            if rec.get("daily_open_days_verified") is True:
                issues.append(f"hk:{y}: formal annual schedule must not claim daily_open_days_verified=true")
    # v486：绑定生产港股日历文件自报的元数据与独立证据报告，防止只改说明性
    # 元数据（official_verified_years / evidence_partial_years / manifest 哈希）
    # 就把证据缺口年谎报为已核验。
    try:
        import hk_official_calendar as HKC
        hk_prov = HKC.provenance()
    except Exception as exc:  # noqa: BLE001
        issues.append(f"hk_calendar: provenance unavailable: {type(exc).__name__}: {exc}")
    else:
        if hk_prov.get("complete_open_dates") is not True:
            issues.append("hk_calendar: production official-history calendar missing/invalid")
        if (str(hk_prov.get("coverage_start")) != "1990-01-01"
                or str(hk_prov.get("coverage_end")) != "2027-12-31"):
            issues.append(
                "hk_calendar: unexpected coverage "
                f"{hk_prov.get('coverage_start')}..{hk_prov.get('coverage_end')}"
            )
        if (str(hk_prov.get("evidence_manifest_canonical_sha256") or "")
                != str(report.get("manifest_sha256") or "")):
            issues.append(
                "hk_calendar: evidence_manifest_canonical_sha256 does not match "
                "the verified evidence manifest"
            )
        expected_verified = sorted(
            int(y) for y in (report.get("official_verified_years") or {}).get("hk", [])
        )
        expected_partial = sorted(
            int(y) for y, rec in hk_years.items()
            if str((rec or {}).get("status") or "") == "evidence_partial"
        )
        try:
            got_verified = sorted(int(y) for y in hk_prov.get("official_verified_years") or [])
            got_partial = sorted(int(y) for y in hk_prov.get("evidence_partial_years") or [])
            got_daily = sorted(int(y) for y in hk_prov.get("daily_open_days_verified_years") or [])
        except (TypeError, ValueError):
            got_verified, got_partial, got_daily = None, None, None
        if got_verified != expected_verified:
            issues.append(
                "hk_calendar: official_verified_years metadata does not match verified "
                f"evidence: {got_verified} != {expected_verified}"
            )
        if got_partial != expected_partial:
            issues.append(
                "hk_calendar: evidence_partial_years metadata does not match evidence "
                f"status: {got_partial} != {expected_partial}"
            )
        expected_daily = sorted(daily_record_years)
        if got_daily != expected_daily:
            issues.append(
                "hk_calendar: daily_open_days_verified_years metadata must cover "
                f"the daily-record years 1990-2011 and 2014, got {got_daily}"
            )
    coverage = {
        "ok": not issues,
        "official_verified_ranges": report.get("official_verified_ranges") or {},
        "evidence_partial_years": {k: sorted(v) for k, v in partial.items()},
        "pending_hsi_repair_years": report.get("pending_hsi_repair_years") or {},
        "production_unavailable_years": report.get("production_unavailable_years") or {},
        "daily_open_days_verified_years": {
            "hk": sorted(
                int(y) for y, rec in hk_years.items()
                if (rec or {}).get("daily_open_days_verified") is True
            )
        },
        "manifest_sha256": report.get("manifest_sha256"),
        "benchmarks_sha256": report.get("benchmarks_sha256"),
        "totals": report.get("totals") or {},
    }
    return issues, coverage


def _date_consistency_issues(results: dict[str, Any], dist_manifest: dict[str, Any],
                             emb_texts: dict[str, str], parent_text: str,
                             blobs: dict[str, bytes], manifest: dict[str, Any]) -> list[str]:
    """核对最新交易日、全市场估值分布最新统计日、默认图/统计日之后与旧术语清理。"""
    issues: list[str] = []
    counts = results.get("counts") or {}
    st = counts.get("latest_trading_day_by_area") or {}
    dt_ = dist_manifest.get("latest_trading_day_by_area") or {}
    # 旧式最小夹具/历史合成分布清单没有最新交易日字段：不将其冒充新结构。
    if not st or not dt_:
        return []
    if dt_ != st:
        issues.append(f"分布清单最新交易日 {dt_!r} != results {st!r}")
    targets = manifest.get("targets") or {}
    if targets:
        _tg = {str(k): str(v)[:10] for k, v in targets.items() if v}
        if _tg != {str(k): str(v)[:10] for k, v in st.items()}:
            issues.append(f"build_info targets {_tg!r} != results 最新交易日 {st!r}")
    if list(dist_manifest.get("target_unconfirmed") or []) != list(results.get("target_unconfirmed") or []):
        issues.append("分布/选指的交易日未确认市场不一致")
    texts = {
        "screen_html": emb_texts.get("screen", ""),
        "distribution_html": emb_texts.get("distribution", ""),
        "parent_html": parent_text,
    }
    for role, name in (("screen/report.md", "screen_md"),
                       ("distribution/report.md", "dist_md")):
        rel = next((a["path"] for a in manifest.get("artifacts") or []
                    if a.get("role") == role), "")
        if rel and rel in blobs:
            texts[name] = blobs[rel].decode("utf-8", errors="replace")
    # v485：硬扫公开面，禁止内部日期字段名回潮。只扫对外 HTML/MD/CSV；
    # results/manifest/seal/audit 等内部证据仍保留这些字段供独立审计消费。
    for name, txt in texts.items():
        for token in PUBLIC_FORBIDDEN_DATE_TOKENS:
            if token in txt:
                issues.append(f"{name} 仍含内部日期字段/完整性字样：{token}")
    for art in manifest.get("artifacts") or []:
        role = str(art.get("role") or "")
        rel = str(art.get("path") or "")
        if not (role.startswith("screen/") or role.startswith("distribution/")):
            continue
        if not rel.lower().endswith(".csv"):
            continue
        raw_csv = blobs.get(rel)
        if raw_csv is None:
            continue
        csv_text = raw_csv.decode("utf-8-sig", errors="replace")
        for token in PUBLIC_FORBIDDEN_DATE_TOKENS:
            if token in csv_text:
                issues.append(f"{role} 仍含内部日期字段/完整性字样：{token}")
    labels = {"cn": "A股", "hk": "港股", "us": "美股"}
    mode = dist_manifest.get("date_mode") or counts.get("date_mode") or "latest"
    label_word = "指定历史交易日" if mode == "historical" else "最新交易日"
    for name, txt in texts.items():
        for area, lab in labels.items():
            if area not in st:
                continue
            found = re.findall(
                re.escape(lab) + r"（\d+）" + re.escape(label_word)
                + r" (\d{4}-\d{2}-\d{2})", txt)
            if name in ("screen_html", "distribution_html"):
                # 合并页父页头已有唯一日期行；内嵌子报告不得再重复自己的日期句。
                if found:
                    issues.append(f"{name} 内嵌子报告仍重复 {lab} {label_word}日期句")
            else:
                if not found:
                    issues.append(f"{name} 缺少 {lab} {label_word}页头")
                elif any(d != st[area] for d in found):
                    issues.append(
                        f"{name} {lab} {label_word} {sorted(set(found))} != results {st[area]}")
                elif name == "parent_html" and len(found) != 1:
                    issues.append(f"{name} {lab} {label_word}日期句应只出现一次，实际 {len(found)} 次")
        if "实际数据日" in txt:
            issues.append(f"{name} 仍残留旧术语“实际数据日”")

    lsd = dist_manifest.get("latest_stats_day")
    by_metric = dist_manifest.get("stats_day_by_metric") or {}
    if lsd:
        needle = f"全市场估值分布最新统计日：{lsd}"
        for name in ("parent_html", "dist_md"):
            if needle not in texts.get(name, ""):
                issues.append(f"{name} 缺少 {needle}")
        for name in ("distribution_html", "screen_html"):
            if needle in texts.get(name, ""):
                issues.append(f"{name} 内嵌子报告仍重复 {needle}")
        if texts.get("parent_html", "").count(needle) != 1:
            issues.append(
                f"parent_html {needle} 应只出现一次，实际 {texts.get('parent_html', '').count(needle)} 次")
    else:
        for name in ("parent_html", "dist_md"):
            if "全市场估值分布最新统计日：无三指标同一可用日" not in texts.get(name, ""):
                issues.append(f"{name} 未披露“无三指标同一可用日”并按指标列示统计日")
    # 历史清单与 number_manifest 的最新统计日/逐指标统计日必须一致。
    hist_rel = next((a["path"] for a in manifest.get("artifacts") or []
                     if a.get("role") == "distribution/history_manifest.json"), "")
    if hist_rel and hist_rel in blobs:
        try:
            hm = json.loads(blobs[hist_rel].decode("utf-8"))
            if hm.get("latest_stats_day") != lsd or (hm.get("stats_day_by_metric") or {}) != by_metric:
                issues.append("history_manifest 与 number_manifest 的统计日/逐指标统计日不一致")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"history_manifest 统计日核对异常：{type(exc).__name__}: {exc}")
    # 统计日之后原始记录不暗删：各指标原始末端必须仍在完整CSV与 tail_dates_by_metric 中。
    ends = dist_manifest.get("end_by_metric") or {}
    tails = dist_manifest.get("tail_dates_by_metric") or {}
    for metric in ("PE", "PB", "PS"):
        end = str(ends.get(metric) or "")
        csv_rel = next((a["path"] for a in manifest.get("artifacts") or []
                        if a.get("role") == f"distribution/distribution_{metric}.csv"), "")
        if csv_rel and csv_rel in blobs and end:
            try:
                raw_rows = list(csv.DictReader(
                    blobs[csv_rel].decode("utf-8-sig").splitlines()))
                last = str(raw_rows[-1].get("日期") or "") if raw_rows else ""
            except Exception as exc:  # noqa: BLE001
                issues.append(f"{metric} 完整CSV读取异常：{type(exc).__name__}")
                continue
            if last != end:
                issues.append(f"{metric} 完整CSV末日 {last!r} != end_by_metric {end!r}（尾日被删或未保留）")
        if lsd and end and end > lsd and end not in (tails.get(metric) or []):
            issues.append(f"{metric} 统计日之后日期 {end} 未登记在 tail_dates_by_metric（未纳入默认图但必须保留）")
    return issues


def _snapshot_files(root: pathlib.Path, out: pathlib.Path,
                    manifest: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, Any], dict[str, str]]:
    """一次性读入受审字节快照；后续检查都只用内存字节，防止审计中换文件。"""
    blobs: dict[str, bytes] = {}
    report_rel = str((manifest.get("report") or {}).get("path") or "")
    rp = C.safe_relpath(root, report_rel)
    if rp is not None and rp.is_file():
        blobs[report_rel] = rp.read_bytes()
    for a in manifest.get("artifacts") or []:
        if not isinstance(a, dict):
            continue
        rel = str(a.get("path") or "")
        p = C.safe_relpath(root, rel)
        if p is not None and p.is_file():
            blobs[rel] = p.read_bytes()
            if p.stat().st_size <= 128 * 1024 * 1024:
                pass
    return blobs, manifest, {}


def _kv_dec(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def _kv_size_yuan(x: dict[str, Any]) -> Decimal | None:
    """优先未舍入规模；兼容旧 key_values 仅有 size_exact_yi/size 的行。"""
    for key in ("oracle_size_yuan", "size_yuan"):
        d = _kv_dec(x.get(key))
        if d is not None:
            return d
    for key in ("size_exact_yi", "size"):
        d = _kv_dec(x.get(key))
        if d is not None:
            return d * Decimal("100000000")
    return None


def _kv_fee_inputs(x: dict[str, Any]) -> tuple[Decimal | None, bool]:
    fee_ok = (x.get("fee_complete") is True and x.get("fee") is not None
              and not x.get("fee_missing_components"))
    fee = _kv_dec(x.get("fee")) if fee_ok else None
    return fee, bool(fee_ok and fee is not None)


def _kv_tie_inputs(x: dict[str, Any]) -> dict[str, Any]:
    fee, fee_ok = _kv_fee_inputs(x)
    prem = _kv_dec(x.get("premium_pct"))
    if prem is not None:
        prem = abs(prem)
    return {
        "fee": fee, "fee_ok": fee_ok,
        "premium_abs": prem,
        "premium_basis": str(x.get("premium_basis") or ""),
        "amount_avg_20d": _kv_dec(x.get("amount_avg_20d")),
        "shares_date": str(x.get("shares_date") or "")[:10],
        "nav_date": str(x.get("nav_date") or "")[:10],
        "trade_date": str(x.get("trade_date") or "")[:10],
    }


def _kv_same_dates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    aa, bb = _kv_tie_inputs(a), _kv_tie_inputs(b)
    return bool(aa["shares_date"] and aa["nav_date"]
                and aa["shares_date"] == bb["shares_date"]
                and aa["nav_date"] == bb["nav_date"])


def _kv_etf_cmp(a: dict[str, Any], b: dict[str, Any]) -> int:
    """同 calc_oracle：未舍入规模降序；同规模仅同口径同日启动全序。"""
    sa, sb = _kv_size_yuan(a), _kv_size_yuan(b)
    if sa != sb:
        if sa is None:
            return 1
        if sb is None:
            return -1
        return -1 if sa > sb else 1
    ta, tb = _kv_tie_inputs(a), _kv_tie_inputs(b)
    code_cmp = (str(a.get("code") or "") > str(b.get("code") or "")) - (
        str(a.get("code") or "") < str(b.get("code") or ""))
    if not _kv_same_dates(a, b):
        return code_cmp
    if not (ta["fee_ok"] and tb["fee_ok"]):
        return code_cmp
    if ta["fee"] != tb["fee"]:
        return -1 if ta["fee"] < tb["fee"] else 1
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["nav_date"] == tb["nav_date"]
            and ta["premium_abs"] is not None and tb["premium_abs"] is not None):
        return code_cmp
    if (ta["premium_basis"] == tb["premium_basis"]
            and ta["premium_abs"] != tb["premium_abs"]):
        return -1 if ta["premium_abs"] < tb["premium_abs"] else 1
    if not (ta["trade_date"] and ta["trade_date"] == tb["trade_date"]
            and ta["amount_avg_20d"] is not None and tb["amount_avg_20d"] is not None):
        return code_cmp
    if ta["amount_avg_20d"] != tb["amount_avg_20d"]:
        return -1 if ta["amount_avg_20d"] > tb["amount_avg_20d"] else 1
    return code_cmp


def _kv_unknown_is_threat(u: dict[str, Any], best: dict[str, Any]) -> bool:
    us, bs = _kv_size_yuan(u), _kv_size_yuan(best)
    if us is None or bs is None:
        return True
    if us < bs:
        return not _kv_same_dates(u, best)
    return True


def _kv_pruned_issues(x: dict[str, Any], best: dict[str, Any], *,
                      best_code: str, best_size: Decimal) -> list[str]:
    code = str(x.get("code") or "?")
    issues: list[str] = []
    if x.get("verification_state") != "not_evaluated":
        issues.append(f"{code}: 提前停止深查候选状态应为 not_evaluated")
    if x.get("pruned") is not True or x.get("not_evaluated") is not True:
        issues.append(f"{code}: 提前停止深查缺少 pruned/not_evaluated 标记")
    if x.get("verification_reason") != _ETF_PRUNED_TEXT:
        issues.append(f"{code}: 对外说明不是统一短句")
    if x.get("verification_label") != _ETF_PRUNED_TEXT:
        issues.append(f"{code}: 对外标签不是统一短句")
    cs = _kv_size_yuan(x)
    if cs is None or not (cs < best_size):
        issues.append(f"{code}: 未能证明未舍入规模严格小于已选 {best_code}")
    if not _kv_same_dates(x, best):
        issues.append(f"{code}: 与已选 {best_code} 的份额/净值实际日期并非同口径同日")
    basis = x.get("prune_basis")
    if not isinstance(basis, dict):
        issues.append(f"{code}: 缺少 prune_basis 同口径同日证据")
    else:
        if basis.get("reason") != "same_caliber_dates_size_strictly_smaller_than_qualified_best":
            issues.append(f"{code}: prune_basis.reason 非法")
        if str(basis.get("best_code") or "") != best_code:
            issues.append(f"{code}: prune_basis.best_code 非已选最优")
        if _kv_dec(basis.get("best_size_yuan")) != best_size:
            issues.append(f"{code}: prune_basis.best_size_yuan 与已选规模不符")
        if _kv_dec(basis.get("candidate_size_yuan")) != cs:
            issues.append(f"{code}: prune_basis.candidate_size_yuan 与候选规模不符")
        tx, tb = _kv_tie_inputs(x), _kv_tie_inputs(best)
        for side, tv in (("candidate", tx), ("best", tb)):
            for field in ("shares_date", "nav_date"):
                if str(basis.get(f"{side}_{field}") or "")[:10] != tv[field]:
                    issues.append(f"{code}: prune_basis.{side}_{field} 与冻结字段不符")
    return issues


def _key_values_check(kv: dict[str, Any], counts: dict[str, Any],
                      kv_sha: str, claims_sha: str, claims_obj: Any) -> tuple[bool, list[str]]:
    bad: list[str] = []
    ok = bool(kv.get("counts") == counts)
    rows = kv.get("rows") or []
    if len(rows) != int(counts.get("total", -1)):
        ok = False
        bad.append("rows total mismatch")
    if len({x.get("row_key") for x in rows}) != len(rows):
        ok = False
        bad.append("duplicate row_key")
    for st in ("selected", "rejected", "unjudged"):
        if sum(1 for x in rows if x.get("status") == st) != int(counts.get(st, 0)):
            ok = False
            bad.append(f"rows status {st} mismatch")
    sel = kv.get("selected") or []
    if len(sel) != int(counts.get("selected", 0)):
        ok = False
        bad.append("selected ledger count mismatch")
    for row in sel:
        key = row.get("index_code")
        try:
            sy = Decimal(str(row.get("shares_raw_value"))) * Decimal("10000") * Decimal(str(row.get("nav")))
            if row.get("size_yuan") is None or Decimal(str(row["size_yuan"])) != sy:
                bad.append(f"{key}: size formula mismatch")
            if not sy > Decimal("200000000"):
                bad.append(f"{key}: selected but size <= 2亿")
        except (InvalidOperation, TypeError, ValueError):
            bad.append(f"{key}: invalid size inputs")
        if row.get("a_speed") is None:
            bad.append(f"{key}: missing a_speed")
        if not row.get("current_pcts") or any(row["current_pcts"].get(m) is None for m in ("PE", "PB", "PS")):
            bad.append(f"{key}: missing current_pcts")
        if any((v or {}).get("passed") is not True for v in (row.get("c5") or {}).values()):
            bad.append(f"{key}: selected C5 not all passed")
        cand = row.get("etfs") or []
        if cand:
            try:
                q = [x for x in cand if x.get("verification_state") == "qualified"]
                u = [x for x in cand if x.get("verification_state") == "unknown"]
                stopped = [
                    x for x in cand
                    if x.get("verification_state") == "not_evaluated"
                    or x.get("pruned") is True
                ]
                if not q:
                    bad.append(f"{key}: selected without qualified candidate")
                else:
                    best = sorted(q, key=functools.cmp_to_key(_kv_etf_cmp))[0]
                    if str(best.get("code")) != str(row.get("etf_code")):
                        bad.append(f"{key}: selected not max qualified after full same-size order")
                    bsz = _kv_size_yuan(best)
                    if bsz is None:
                        bad.append(f"{key}: max qualified missing exact size")
                    list_confirmed = row.get("list_confirmed", True) is not False
                    if stopped and not list_confirmed:
                        bad.append(f"{key}: list unconfirmed but candidates were stopped early")
                    threats = [x for x in u if _kv_unknown_is_threat(x, best)]
                    for x in stopped:
                        bad.extend(_kv_pruned_issues(
                            x, best, best_code=str(best.get("code") or ""),
                            best_size=bsz if bsz is not None else Decimal("-1")))
                    expected = bool(not threats and list_confirmed)
                    if bool(row.get("size_max_proven")) != expected:
                        bad.append(f"{key}: size_max_proven mismatch")
            except (InvalidOperation, TypeError, ValueError):
                bad.append(f"{key}: candidate size invalid")
    return ok and not bad, bad[:20]


def _warning_text(value: Any, *, html_encoded: bool = False) -> str:
    """三面提示的统一传输归一化：只消除编码/换行/NFC差异，不改变措辞。"""
    text = "" if value is None else str(value)
    if html_encoded:
        text = _html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    text = unicodedata.normalize("NFC", text)
    return "\n".join(part.strip() for part in text.strip().split("\n"))


def _has_public_unproven_label(text: str) -> bool:
    """是否出现“未证实为规模最大”的公开标签；允许正常附加原因。"""
    return PUBLIC_SIZE_UNPROVEN_LABEL in text or (
        "未证实" in text and "规模最大" in text
    )


def _warning_from_div(text: str) -> str | None:
    """从入选行公开提示 div 取文本；只有带 ⚠ 的 div 才是告警面。"""
    raw = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw.startswith("⚠"):
        return None
    raw = raw[1:]
    if raw.startswith("\ufe0f"):
        raw = raw[1:]
    return _warning_text(raw)


class _SelectedWarningHTMLParser(HTMLParser):
    """只解析 doc-scr 的 table.selected/tbody/tr.sel-row，不读现行磁盘或渲染器。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.selected_depth: int | None = None
        self.tbody_depth: int | None = None
        self.row: dict[str, Any] | None = None
        self.rows: list[dict[str, Any]] = []
        self.div_buffers: list[list[str]] = []
        self.captures: list[tuple[str, str, list[str]]] = []
        self.cells: list[tuple[str, set[str], str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {str(k): ("" if v is None else str(v)) for k, v in attrs}
        classes = ad.get("class", "").split()
        self.stack.append(tag)
        depth = len(self.stack)
        if tag == "table" and "selected" in classes:
            self.selected_depth = depth
        if self.selected_depth is not None and depth > self.selected_depth and tag == "tbody":
            self.tbody_depth = depth
        if (self.selected_depth is not None and self.tbody_depth is not None
                and tag == "tr" and "sel-row" in classes):
            self.row = {
                "code": _html.unescape(ad.get("data-code", "")).strip(),
                "warnings": [], "warning_places": [], "idx_codes": [], "etf_codes": [],
                "rank": ad.get("data-rank", ""),
            }
            self.rows.append(self.row)
            self.div_buffers = []
            self.captures = []
            self.cells = []
        if self.row is not None:
            if tag in ("td", "th"):
                self.cells.append((tag, set(classes), ad.get("rowspan", "")))
            if tag == "div":
                self.div_buffers.append([])
            if tag == "br":
                for buf in self.div_buffers:
                    buf.append("\n")
            for cls in classes:
                if cls in ("idx-code", "idx-etfcode"):
                    self.captures.append((tag, cls, []))

    def handle_data(self, data: str) -> None:
        if self.row is None:
            return
        for buf in self.div_buffers:
            buf.append(data)
        for _tag, _cls, buf in self.captures:
            buf.append(data)

    def _pop_capture(self, tag: str) -> None:
        if self.row is None:
            return
        for i in range(len(self.captures) - 1, -1, -1):
            ctag, cls, buf = self.captures[i]
            if ctag != tag:
                continue
            self.captures.pop(i)
            val = _warning_text("".join(buf))
            if cls == "idx-code":
                self.row["idx_codes"].append(val)
            elif cls == "idx-etfcode":
                self.row["etf_codes"].append(val)
            return

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.row is not None:
            if tag == "div" and self.div_buffers:
                val = _warning_from_div("".join(self.div_buffers.pop()))
                if val is not None:
                    self.row["warnings"].append(val)
                    self.row["warning_places"].append({
                        "in_idxcell": any("idxcell" in c[1] for c in self.cells),
                        "rowspan": self.cells[-1][2] if self.cells else "",
                    })
            self._pop_capture(tag)
            if tag in ("td", "th"):
                for i in range(len(self.cells) - 1, -1, -1):
                    if self.cells[i][0] == tag:
                        self.cells.pop(i)
                        break
        if tag == "tr":
            self.row = None
            self.div_buffers = []
            self.captures = []
            self.cells = []
        if self.tbody_depth is not None and tag == "tbody" and self.tbody_depth == len(self.stack):
            self.tbody_depth = None
        if self.selected_depth is not None and tag == "table" and self.selected_depth == len(self.stack):
            self.selected_depth = None
        if self.stack:
            self.stack.pop()


def _identity_from_three_lines(cell: str, *, markdown: bool) -> tuple[str, str]:
    """从公共首列解析指数代码、ETF 代码；必须正好三行。"""
    text = str(cell or "")
    if markdown:
        text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if len(lines) != 3:
        return "", ""
    first = lines[0].strip().rsplit(" ", 1)
    second = lines[1].strip().split(" ", 1)
    code = first[1].strip() if len(first) == 2 else ""
    etf = second[0].strip() if second and second[0].strip() else ""
    return code, etf


def _md_warning_row(line: str) -> list[str] | None:
    raw = line.strip()
    if not raw.startswith("|"):
        return None
    raw = raw[1:]
    if raw.endswith("|"):
        raw = raw[:-1]
    return [part.strip() for part in raw.split("|")]


def _parse_public_warning_csv(raw: bytes, issues: list[str]) -> list[dict[str, str]]:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        issues.append(f"selected.csv：不是合法 UTF-8（{type(exc).__name__}）")
        return []
    reader = csv.DictReader(io.StringIO(text, newline=""))
    fields = list(reader.fieldnames or [])
    for need in ("指数/ETF/规模", "规模最大核验"):
        if need not in fields:
            issues.append(f"selected.csv：缺少列 {need}")
            return []
    out: list[dict[str, str]] = []
    try:
        for i, row in enumerate(reader, 1):
            if None in row or any(v is None for v in row.values()):
                issues.append(f"selected.csv：第 {i} 行列数畸形")
                continue
            code, etf = _identity_from_three_lines(row.get("指数/ETF/规模", ""), markdown=False)
            if not code or not etf:
                issues.append(f"selected.csv：第 {i} 行指数/ETF 身份列不是三行可解析结构")
            out.append({
                "code": code, "etf_code": etf,
                "prompt": _warning_text(row.get("规模最大核验", "")),
            })
    except csv.Error as exc:
        issues.append(f"selected.csv：解析失败 {type(exc).__name__}: {exc}")
    return out


def _parse_public_warning_md(raw: bytes, issues: list[str]) -> tuple[list[dict[str, str]], bool]:
    """返回入选表记录、是否存在入选章节/表格。"""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        issues.append(f"report.md：不是合法 UTF-8（{type(exc).__name__}）")
        return [], False
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start = next((i for i, ln in enumerate(lines) if ln.strip() == "## 入选清单"), None)
    if start is None:
        issues.append("report.md：缺少“## 入选清单”章节")
        return [], False
    section: list[str] = []
    for ln in lines[start + 1:]:
        if ln.strip().startswith("## "):
            break
        section.append(ln)
    table = [ln for ln in section if ln.lstrip().startswith("|")]
    if not table:
        return [], True
    header = _md_warning_row(table[0])
    if not header or len(header) < 2:
        issues.append("report.md：入选表表头畸形")
        return [], True
    if "指数/ETF/规模" not in header or "规模最大核验" not in header:
        issues.append("report.md：入选表缺少“指数/ETF/规模”或“规模最大核验”列")
        return [], True
    identity_col = header.index("指数/ETF/规模")
    prompt_col = header.index("规模最大核验")
    sep_cells = _md_warning_row(table[1]) if len(table) >= 2 else None
    if not sep_cells or not all(re.fullmatch(r":?-{3,}:?", c.strip()) for c in sep_cells):
        issues.append("report.md：入选表缺分隔行或分隔行畸形")
        return [], True
    out: list[dict[str, str]] = []
    for i, ln in enumerate(table[2:], 1):
        cells = _md_warning_row(ln) or []
        if len(cells) != len(header):
            issues.append(f"report.md：入选表第 {i} 行解析为 {len(cells)} 列，期望 {len(header)} 列（提示可能含未转义分隔符）")
            continue
        code, etf = _identity_from_three_lines(cells[identity_col], markdown=True)
        if not code or not etf:
            issues.append(f"report.md：入选表第 {i} 行指数/ETF 身份列不是三行可解析结构")
        prompt_raw = re.sub(r"<br\s*/?>", "\n", cells[prompt_col], flags=re.I)
        out.append({
            "code": code, "etf_code": etf,
            "prompt": _warning_text(prompt_raw),
        })
    return out, True


def _audit_flat_warning_surface(name: str, records: list[dict[str, str]],
                                expected: dict[str, dict[str, str]],
                                issues: list[str]) -> list[str]:
    codes: list[str] = []
    counts: dict[str, int] = {}
    for rec in records:
        code = str(rec.get("code") or "")
        codes.append(code)
        counts[code] = counts.get(code, 0) + 1
    if len(records) != len(expected):
        issues.append(f"{name}：入选行数 {len(records)} != results.selected {len(expected)}")
    for code, n in sorted(counts.items()):
        if not code:
            issues.append(f"{name}：存在无法解析指数代码的入选行")
        if n > 1:
            issues.append(f"{name}：指数 {code or '?'} 重复 {n} 行")
        if code not in expected:
            issues.append(f"{name}：出现非入选/未知指数代码 {code or '?'}")
    for code in expected:
        if counts.get(code, 0) == 0:
            issues.append(f"{name}：缺少入选指数 {code}")
    for rec in records:
        code = str(rec.get("code") or "")
        exp = expected.get(code)
        if exp is None:
            continue
        if str(rec.get("etf_code") or "") != exp["etf_code"]:
            issues.append(
                f"{name}：{code} 的 ETF 代码 {rec.get('etf_code')!r} != {exp['etf_code']!r}")
        if str(rec.get("prompt") or "") != exp["prompt"]:
            issues.append(
                f"{name}：{code} 的完整提示与冻结 results 不一致"
                f"（期望 {exp['prompt']!r}，实际 {rec.get('prompt')!r}）")
    return codes


def audit_public_warning_surfaces(results: dict[str, Any], emb_texts: dict[str, str],
                                  blobs: dict[str, bytes],
                                  manifest: dict[str, Any]) -> tuple[list[str], dict[str, Any]]:
    """v482：入选指数公开完整提示三面专项审计（只用冻结 results/嵌入 HTML/附件字节）。

    size_max_proven/size_max_label 已由 audit_oracle_ext 独立复算；这里再次强制
    标签与复算结果一致，并要求它在公开 note 和三面中“该有必有、不该有不得有”。
    """
    issues: list[str] = []
    surface: dict[str, str] = {}
    for a in manifest.get("artifacts") or []:
        if isinstance(a, dict):
            surface[str(a.get("role") or "")] = str(a.get("path") or "")
    expected: dict[str, dict[str, str]] = {}
    for row in results.get("rows") or []:
        if not isinstance(row, dict) or row.get("status") != "selected":
            continue
        code = str(row.get("code") or "").strip()
        etf_code = str((row.get("etf") or {}).get("code") or "").strip()
        if not code or not etf_code:
            issues.append(f"results：入选行缺少指数/ETF 代码（{code or '?'} / {etf_code or '?'}）")
        if code and code in expected:
            issues.append(f"results：入选指数 {code} 重复")
        proven = row.get("size_max_proven")
        label = str(row.get("size_max_label") or "")
        prompt = _warning_text(row.get("note") or "")
        wanted_label = "" if proven is True else PUBLIC_SIZE_UNPROVEN_LABEL
        if not isinstance(proven, bool):
            issues.append(f"results：{code} size_max_proven 非布尔")
        elif label != wanted_label:
            issues.append(
                f"results：{code} size_max_label={label!r} != 独立复算应得 {wanted_label!r}")
        if proven is True:
            if _has_public_unproven_label(prompt):
                issues.append(f"results：{code} 已证实规模最大却在公开 note 含“未证实”标签")
        elif proven is False:
            if wanted_label not in prompt:
                issues.append(
                    f"results：{code} 未证实规模最大但公开 note 缺必需标签 {wanted_label!r}")
        if code:
            expected[code] = {"etf_code": etf_code, "prompt": prompt}

    cov: dict[str, Any] = {
        "selected": len(expected), "surfaces": {},
        "labels": {"required_unproven": 0},
    }
    for exp in expected.values():
        if PUBLIC_SIZE_UNPROVEN_LABEL in exp["prompt"]:
            cov["labels"]["required_unproven"] += 1

    # 1) 合并 HTML 的 doc-scr（不是现行磁盘/未合并子 HTML）。
    html_text = emb_texts.get("screen")
    html_codes: list[str] = []
    if not isinstance(html_text, str) or not html_text.strip():
        issues.append("doc-scr：缺少可审计的内嵌选指 HTML")
    else:
        parser = _SelectedWarningHTMLParser()
        try:
            parser.feed(html_text)
            parser.close()
        except Exception as exc:  # noqa: BLE001
            issues.append(f"doc-scr：选中表解析异常 {type(exc).__name__}: {exc}")
        html_rows = parser.rows
        cov["surfaces"]["html_sel_rows"] = len(html_rows)
        if len(html_rows) != 3 * len(expected):
            issues.append(
                f"doc-scr：tr.sel-row 行数 {len(html_rows)} != 3×入选数 {3 * len(expected)}")
        i = 0
        html_groups: dict[str, dict[str, Any]] = {}
        while i < len(html_rows):
            code = str(html_rows[i].get("code") or "")
            j = i + 1
            while j < len(html_rows) and str(html_rows[j].get("code") or "") == code:
                j += 1
            group = html_rows[i:j]
            run = len(group)
            if not code:
                issues.append("doc-scr：存在缺少 data-code 的 tr.sel-row")
            if run != 3:
                issues.append(f"doc-scr：指数 {code or '?'} 应恰好3行，实际 {run} 行（缺失/重复/串行）")
            if code in html_groups:
                issues.append(f"doc-scr：指数 {code} 出现多个不连续的三行组（重复/串行）")
            idx_codes = [v for r in group for v in r.get("idx_codes", [])]
            etf_codes = [v for r in group for v in r.get("etf_codes", [])]
            warnings = [v for r in group for v in r.get("warnings", [])]
            warning_rows = [list(r.get("warnings") or []) for r in group]
            warning_places = [p for r in group for p in (r.get("warning_places") or [])]
            if idx_codes != [code]:
                issues.append(f"doc-scr：{code or '?'} 三行组的指数代码单元格 {idx_codes!r} != [{code!r}]")
            exp = expected.get(code)
            if exp is None:
                if code:
                    issues.append(f"doc-scr：出现非入选/未知指数代码 {code}")
            else:
                if etf_codes != [exp["etf_code"]]:
                    issues.append(
                        f"doc-scr：{code} 的 ETF 代码单元格 {etf_codes!r} != [{exp['etf_code']!r}]")
                want_warnings = [exp["prompt"]] if exp["prompt"] else []
                if warnings != want_warnings:
                    issues.append(
                        f"doc-scr：{code} 告警 div/完整提示不一致"
                        f"（期望 {want_warnings!r}，实际 {warnings!r}）")
            html_groups[code] = {"run": run, "warnings": warnings}
            # v485：告警不仅要文字一致，还必须按公开展示规则只出现在首行的
            # td.idxcell 内；只拍平三行 warnings 会漏放“移到第二行/普通单元格”。
            warn_row_idx = [n for n, row_warnings in enumerate(warning_rows) if row_warnings]
            if warn_row_idx and warn_row_idx != [0]:
                issues.append(
                    f"doc-scr：{code or '?'} 公开提示必须只在首行，实际出现在行 {warn_row_idx}")
            if any(not bool(p.get("in_idxcell")) for p in warning_places):
                issues.append(
                    f"doc-scr：{code or '?'} 公开提示必须是首行 td.idxcell 内的 ⚠ 告警")
            if code:
                html_codes.append(code)
            i = j
        for code in expected:
            if code not in html_groups:
                issues.append(f"doc-scr：缺少入选指数 {code}")

    # 2) selected.csv（冻结 blob，不读 live 路径）。
    csv_rel = surface.get("screen/selected.csv", "")
    csv_codes: list[str] = []
    if not csv_rel or csv_rel not in blobs:
        issues.append("selected.csv：冻结快照缺少该附件")
    else:
        csv_records = _parse_public_warning_csv(blobs[csv_rel], issues)
        cov["surfaces"]["csv_rows"] = len(csv_records)
        csv_codes = _audit_flat_warning_surface("selected.csv", csv_records, expected, issues)

    # 3) report.md 入选表末列（冻结 blob）。
    md_rel = surface.get("screen/report.md", "")
    md_codes: list[str] = []
    if not md_rel or md_rel not in blobs:
        issues.append("report.md：冻结快照缺少该附件")
    else:
        md_records, has_section = _parse_public_warning_md(blobs[md_rel], issues)
        cov["surfaces"]["md_rows"] = len(md_records)
        if not has_section or (expected and not md_records):
            if not issues or not any(x.startswith("report.md：") for x in issues):
                issues.append("report.md：缺少有入选行的“入选清单”表")
        md_codes = _audit_flat_warning_surface("report.md", md_records, expected, issues)

    # 三个面的入选顺序应完全一致（防行串位）。
    if html_codes != csv_codes:
        issues.append("三面顺序不一致：doc-scr 与 selected.csv 的入选行顺序不同")
    if html_codes != md_codes:
        issues.append("三面顺序不一致：doc-scr 与 report.md 的入选行顺序不同")
    cov["issues"] = issues[:80]
    cov["ok"] = not issues
    return issues, cov


def _write_failure(out: pathlib.Path, report: dict[str, Any]) -> None:
    """失败只写 audit_failure.json；绝不写/保留 seal。"""
    p = out / C.AUDIT_NAME
    if p.exists():
        C.set_readonly(p, False)
        try:
            p.unlink()
        except OSError:
            pass
    s = out / C.SEAL_NAME
    if s.exists():
        C.set_readonly(s, False)
        try:
            s.unlink()
        except OSError:
            pass
    fp = out / C.AUDIT_FAILURE_NAME
    if fp.exists():
        C.set_readonly(fp, False)
    fp.write_bytes(C.canonical_bytes(report))
    C.set_readonly(fp, True)


def run_checks(root: pathlib.Path, out: pathlib.Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """执行全部强制检查（不写 seal）。返回 checks 与 inputs/上下文。"""
    root, out = root.resolve(), out.resolve()
    day = out.name
    checks: list[dict[str, Any]] = []
    ctx: dict[str, Any] = {"root": root, "out": out, "day": day, "checks": checks}
    mp = out / C.MANIFEST_NAME
    if not _check(checks, "manifest.present", mp.is_file() and not C.is_link_like(mp)):
        return checks, ctx
    try:
        manifest_bytes = mp.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        _check(checks, "manifest.parse", False, error=f"{type(exc).__name__}: {exc}")
        return checks, ctx
    ctx["manifest"] = manifest
    ctx["manifest_bytes"] = manifest_bytes
    ctx["manifest_sha256"] = C.sha256_bytes(manifest_bytes)
    ctx["manifest_rel"] = mp.resolve().relative_to(root).as_posix()
    day = str(manifest.get("report_date") or day)
    ctx["day"] = day
    _check(checks, "manifest.schema",
           manifest.get("schema") == C.SCHEMA_MANIFEST
           and isinstance(manifest.get("generation_id"), str)
           and bool(manifest.get("generation_id"))
           and manifest.get("report_key") == f"atlas/{day}")
    # 阶段一：全部受审字节一次读入内存快照。
    try:
        report_rel = str((manifest.get("report") or {}).get("path") or "")
        rp = C.safe_relpath(root, report_rel)
        if rp is None or not rp.is_file():
            _check(checks, "report.hash", False, error="最终报告缺失或路径非法/链接")
            raw = b""
        else:
            raw = rp.read_bytes()
        report_ok = bool(raw) and len(raw) == (manifest.get("report") or {}).get("bytes") \
            and C.sha256_bytes(raw) == (manifest.get("report") or {}).get("sha256")
        _check(checks, "report.hash", report_ok)
        emb_hashes, emb_texts, emb_err = _embedded(raw.decode("utf-8", errors="replace")) if raw else ({}, {}, ["报告为空"])
        _check(checks, "embedded.hash", not emb_err and emb_hashes == (manifest.get("embedded") or {}),
               **({"error": emb_err} if emb_err else {}))
        ctx["embedded_texts"] = emb_texts
        ctx["embedded_hashes"] = emb_hashes
        art_errors = C.validate_artifact_entries(root, manifest.get("artifacts") or [])
        # validate_artifact_entries 要求 generation_manifest 角色；它由本审计器把清单自身
        # 纳入最终 seal.artifacts，这里先把"缺清单自身"的错误剔除再单独加回。
        art_errors = [e for e in art_errors if not e.startswith("缺少必需角色：atlas/generation_manifest.json")]
        bad_files: list[str] = []
        blobs: dict[str, bytes] = {}
        for a in manifest.get("artifacts") or []:
            if not isinstance(a, dict):
                continue
            rel = str(a.get("path") or "")
            p = C.safe_relpath(root, rel)
            if p is None or not p.is_file():
                bad_files.append(f"{rel}:missing_or_unsafe")
                continue
            try:
                data = p.read_bytes()
            except OSError:
                bad_files.append(f"{rel}:unreadable")
                continue
            blobs[rel] = data
            if len(data) != a.get("bytes") or C.sha256_bytes(data) != a.get("sha256"):
                bad_files.append(f"{rel}:hash_mismatch")
        _check(checks, "manifest.artifacts", not art_errors and not bad_files,
               **({"errors": (art_errors + bad_files)[:20]} if (art_errors or bad_files) else {}))
        ctx["blobs"] = blobs
        # 冻结一致性复核：读快照后到落盘前，磁盘字节不得改变（TOCTOU 兜底）。
        changed = []
        if rp is not None and rp.is_file():
            if C.sha256_file(rp) != (manifest.get("report") or {}).get("sha256"):
                changed.append(report_rel)
        for a in manifest.get("artifacts") or []:
            if not isinstance(a, dict):
                continue
            p = C.safe_relpath(root, str(a.get("path") or ""))
            if p is not None and p.is_file() and C.sha256_file(p) != a.get("sha256"):
                changed.append(str(a.get("path")))
        _check(checks, "freeze.stable", not changed, **({"changed": changed[:10]} if changed else {}))
    except Exception as exc:  # noqa: BLE001
        _check(checks, "snapshot.read", False, error=f"{type(exc).__name__}: {exc}")
        return checks, ctx

    # 版本/构建/计数（v470 B1：VERSION 必须存在、可解析且与已签 manifest.version 一致；
    # 缺文件不再视为通过，门禁版本也不能因文件缺失降级为 0。）
    ver_path = root / "VERSION"
    manifest_version_raw = manifest.get("version")
    manifest_version = C.parse_version(manifest_version_raw)
    manifest_version_text = "" if manifest_version_raw is None else str(manifest_version_raw).strip()
    disk_version = ""
    try:
        disk_version = ver_path.read_text(encoding="utf-8").strip() if ver_path.is_file() else ""
    except OSError:
        disk_version = ""
    ver_ok = (bool(ver_path.is_file()) and manifest_version is not None
              and disk_version == manifest_version_text)
    _check(checks, "version.match", ver_ok,
           **({"error": ("VERSION 缺失" if not ver_path.is_file()
                         else "manifest.version/VERSION 非法或不一致")} if not ver_ok else {}))
    try:
        build_info = json.loads(blobs.get(str(next((a["path"] for a in manifest.get("artifacts") or []
                                                       if a.get("role") == "atlas/build_info.json"), ""))).decode("utf-8"))
    except Exception:  # noqa: BLE001
        build_info = {}
    try:
        res_role = next((a["path"] for a in manifest.get("artifacts") or [] if a.get("role") == "screen/results.json"), "")
        results = json.loads(blobs.get(res_role, b"{}").decode("utf-8"))
    except Exception:  # noqa: BLE001
        results = {}
    counts = results.get("counts") or {}
    ctx["counts"] = counts
    ctx["manifest_counts"] = manifest.get("counts") or {}
    ctx["results"] = results
    bid_ok = bool(manifest.get("build_id")) and manifest.get("build_id") == build_info.get("build_id") \
        and manifest.get("build_id") == results.get("build_id")
    _check(checks, "build_id.match", bid_ok)
    total = sum(int(counts.get(k, 0)) for k in ("selected", "rejected", "unjudged"))
    _check(checks, "counts.partition",
           bool(counts) and total == int(counts.get("total", -1))
           and int(counts.get("judged", -1)) == int(counts.get("selected", 0)) + int(counts.get("rejected", 0))
           and counts == (manifest.get("counts") or {}))
    by_area = counts.get("counts_by_area") or {}
    rows = results.get("rows") or []
    area_calc: dict[str, int] = {}
    for r in rows:
        area_calc[r.get("area")] = area_calc.get(r.get("area"), 0) + 1
    _check(checks, "counts.by_area", bool(rows) and by_area == area_calc and sum(area_calc.values()) == int(counts.get("total", -1)))

    # v486：两份子报告、父级页头、Markdown 与 results/seal 的最新交易日/统计日必须一致。
    # 仅在冻结分布 number_manifest 存在时强制（最小交付夹具无分布清单时跳过）。
    date_issues: list[str] = []
    dist_nm_rel = next((a["path"] for a in manifest.get("artifacts") or []
                        if a.get("role") == "distribution/number_manifest.json"), "")
    if dist_nm_rel and dist_nm_rel in blobs:
        try:
            _dm = json.loads(blobs[dist_nm_rel].decode("utf-8"))
            date_issues = _date_consistency_issues(
                results, _dm, emb_texts, raw.decode("utf-8", errors="replace"),
                blobs, manifest)
        except Exception as exc:  # noqa: BLE001
            date_issues.append(f"日期口径一致性检查异常：{type(exc).__name__}: {exc}")
    _check(checks, "dates.subreports", not date_issues,
           **({"issues": date_issues[:20]} if date_issues else {}))

    # claims：唯一映射与 HTML/CSV/MD 三面对账
    try:
        import claims as _claims
        claims_ok = False
        claim_issues: list[str] = []
        claims_obj: dict[str, Any] | None = None
        try:
            claims_path = out / C.CLAIMS_NAME
            claims_bytes = blobs.get(str(next((a["path"] for a in manifest.get("artifacts") or []
                                                if a.get("role") == "atlas/claims.json"), "")))
            if claims_bytes is None and claims_path.is_file():
                claims_bytes = claims_path.read_bytes()
            claims_obj = json.loads((claims_bytes or b"{}").decode("utf-8"))
            _claims.validate_claims(claims_obj)
            iso_day = f"{day[:4]}-{day[4:6]}-{day[6:]}" if len(day) == 8 and day.isdigit() else day
            expected_claims = _claims.claims_from_results(
                results, version=manifest.get("version"), report_date=iso_day,
                build_id=manifest.get("build_id"))
            if _claims.claims_sha256(claims_obj) != _claims.claims_sha256(expected_claims):
                claim_issues.append("claims.json 与 results/VERSION 重建不一致")
            if (manifest.get("claims_sha256") or "") != C.sha256_bytes(claims_bytes or b""):
                claim_issues.append("manifest.claims_sha256 与 claims.json 不符")
            claims_ok = not claim_issues
        except Exception as exc:  # noqa: BLE001
            claim_issues.append(f"{type(exc).__name__}: {exc}")
        _check(checks, "claims.structure", claims_ok, **({"issues": claim_issues[:10]} if claim_issues else {}))
        html_issues: list[str] = []
        if claims_obj is not None and "screen" in emb_texts:
            try:
                html_issues = _claims.reconcile_html_claims(emb_texts["screen"], claims_obj)
            except Exception as exc:  # noqa: BLE001
                html_issues = [f"{type(exc).__name__}: {exc}"]
        else:
            html_issues = ["缺少 claims 或内嵌 screen HTML"]
        _check(checks, "claims.html", not html_issues, **({"issues": html_issues[:10]} if html_issues else {}))
        csv_issues: list[str] = []
        csv_dir = root / "reports_screen" / day
        texts: dict[str, str] = {}
        for st, name in _claims.CSV_COUNT_FILES.items():
            p = csv_dir / name
            if p.is_file():
                texts[st] = p.read_text(encoding="utf-8-sig", errors="replace")
        if claims_obj is not None:
            try:
                csv_issues = _claims.reconcile_csv_counts(claims_obj, texts)
            except Exception as exc:  # noqa: BLE001
                csv_issues = [f"{type(exc).__name__}: {exc}"]
        else:
            csv_issues = ["缺少 claims"]
        _check(checks, "claims.csv", not csv_issues, **({"issues": csv_issues[:10]} if csv_issues else {}))
        md_issues: list[str] = []
        md_path = csv_dir / "report.md"
        if claims_obj is not None and md_path.is_file():
            try:
                md_issues = _claims.reconcile_markdown_counts(
                    md_path.read_text(encoding="utf-8", errors="replace"), claims_obj)
            except Exception as exc:  # noqa: BLE001
                md_issues = [f"{type(exc).__name__}: {exc}"]
        else:
            md_issues = ["缺少 claims 或 screen/report.md"]
        _check(checks, "claims.markdown", not md_issues, **({"issues": md_issues[:10]} if md_issues else {}))
    except Exception as exc:  # noqa: BLE001
        _check(checks, "claims.structure", False, error=f"{type(exc).__name__}: {exc}")

    # key_values
    kv_bad: list[str] = []
    kv_ok = False
    try:
        kv_role = next((a["path"] for a in manifest.get("artifacts") or [] if a.get("role") == "atlas/key_values.json"), "")
        kv_bytes = blobs.get(kv_role)
        kv = json.loads((kv_bytes or b"{}").decode("utf-8"))
        kv_ok = bool(kv_bytes) and manifest.get("key_values_sha256") == C.sha256_bytes(kv_bytes)
        if not kv_ok:
            kv_bad.append("key_values hash mismatch")
        ok2, bad2 = _key_values_check(kv, counts, manifest.get("key_values_sha256") or "",
                                      manifest.get("claims_sha256") or "", None)
        kv_ok = kv_ok and ok2
        kv_bad.extend(bad2)
    except Exception as exc:  # noqa: BLE001
        kv_bad.append(f"{type(exc).__name__}: {exc}")
    _check(checks, "key_values.selected_recompute", kv_ok, **({"bad": kv_bad[:10]} if kv_bad else {}))

    # 输入快照根摘要必须与清单一致
    try:
        recalculated = C.snapshot_root_sha256(
            manifest.get("report") or {}, emb_hashes, manifest.get("artifacts") or [])
        _check(checks, "snapshot.root_hash", recalculated == manifest.get("input_snapshot_root_sha256"))
        ctx["recalculated_root"] = recalculated
    except Exception as exc:  # noqa: BLE001
        _check(checks, "snapshot.root_hash", False, error=f"{type(exc).__name__}: {exc}")

    # v449 起追加独立 oracle 检查（覆盖全部应审行；未覆盖即失败）。
    try:
        import report_oracle_checks
        extra_checks, coverage = report_oracle_checks.run(
            root, out, manifest, blobs, results, embedded_texts=emb_texts)
        checks.extend(extra_checks)
        ctx["coverage"] = coverage
    except ImportError:
        ctx["coverage"] = {"oracle": "not_installed"}
    except Exception as exc:  # noqa: BLE001
        _check(checks, "oracle.run", False, error=f"{type(exc).__name__}: {exc}")
    # v482：入选指数公开完整提示三面专项审计。仅新协议版本强制；旧 v446 最小夹具
    # 只读兼容。版本缺失/非法不得降级为跳过（fail-closed）。
    _warn_version = C.parse_version(manifest.get("version"))
    _warn_required = _warn_version is None or _warn_version >= PUBLIC_WARNING_AUDIT_MIN_VERSION
    if not _warn_required:
        _check(checks, "warnings.public_three_surfaces", True, skipped=True,
               reason=(f"VERSION={_warn_version} < {PUBLIC_WARNING_AUDIT_MIN_VERSION}; "
                       "旧协议夹具不要求三面告警结构"))
        ctx.setdefault("coverage", {})["public_warnings"] = {
            "required": False, "skipped": True,
            "required_from_version": PUBLIC_WARNING_AUDIT_MIN_VERSION,
        }
    else:
        try:
            warn_issues, warn_cov = audit_public_warning_surfaces(
                results, emb_texts, blobs, manifest)
            _check(checks, "warnings.public_three_surfaces", not warn_issues,
                   **({"bad": warn_issues[:30]} if warn_issues else {}))
            ctx.setdefault("coverage", {})["public_warnings"] = {
                "required": True, **warn_cov,
            }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "warnings.public_three_surfaces", False,
                   error=f"{type(exc).__name__}: {exc}")
            ctx.setdefault("coverage", {})["public_warnings"] = {
                "required": True, "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
    # v482/v483：历史官方开市日历证据独立核验。v483 完成 HSI 生产修复；
    # 已核验年份必须覆盖既定最小范围，证据缺口年份如实记 evidence_partial。
    _official_version = C.parse_version(manifest.get("version"))
    _official_required = (
        _official_version is None
        or _official_version >= OFFICIAL_CALENDAR_HISTORY_MIN_VERSION
    )
    if not _official_required:
        _check(checks, "calendar.history_official", True, skipped=True,
               reason=(f"VERSION={_official_version} < {OFFICIAL_CALENDAR_HISTORY_MIN_VERSION}; "
                       "旧协议夹具不要求历史官方日历证据"))
        ctx.setdefault("coverage", {})["official_calendar_history"] = {
            "required": False, "skipped": True,
            "required_from_version": OFFICIAL_CALENDAR_HISTORY_MIN_VERSION,
        }
    else:
        try:
            _oh_issues, _oh_cov = audit_official_calendar_history(root)
            _check(checks, "calendar.history_official", not _oh_issues,
                   **({"bad": _oh_issues[:20]} if _oh_issues else {}))
            ctx.setdefault("coverage", {})["official_calendar_history"] = {
                "required": True, **_oh_cov,
            }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "calendar.history_official", False,
                   error=f"{type(exc).__name__}: {exc}")
            ctx.setdefault("coverage", {})["official_calendar_history"] = {
                "required": True, "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
    # v461：规范化输入回执账本（ETF/candidate B/官方日历）；不冒充全来源原始 HTTP 回执。
    try:
        import source_receipts as SR
        sr_rel = next((str(a.get("path")) for a in (manifest.get("artifacts") or [])
                       if a.get("role") == "atlas/source_receipts.json"), "")
        sr_raw = blobs.get(sr_rel)
        if sr_raw is None and sr_rel:
            sr_raw = (root / sr_rel).read_bytes()
        sr = json.loads((sr_raw or b"{}").decode("utf-8"))
        sr_bad: list[str] = []
        def _is_hash(v: Any) -> bool:
            return (isinstance(v, str) and len(v) == 64
                    and all(c in "0123456789abcdef" for c in v))
        if sr.get("schema") != SR.SCHEMA:
            sr_bad.append("schema_mismatch")
        stored = sr.get("canonical_payload_sha256")
        body = {k: v for k, v in sr.items() if k != "canonical_payload_sha256"}
        calc = C.sha256_bytes(json.dumps(body, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode("utf-8"))
        if not _is_hash(stored) or calc != stored:
            sr_bad.append("canonical_hash_mismatch")
        receipts = sr.get("receipts") if isinstance(sr.get("receipts"), list) else []
        # 冻结常量是唯一标准；账本自报 required_fields 只能逐项相等，不能删减。
        required_fields = set(SR.REQUIRED_FIELDS)
        if set(sr.get("required_fields") or []) != required_fields:
            sr_bad.append("required_fields_tampered")
        _seen_receipt_ids: set[str] = set()
        valid_receipts = 0
        for r in receipts:
            if not isinstance(r, dict):
                sr_bad.append("receipt_not_object")
                continue
            rid = str(r.get("receipt_id") or "")
            if not rid or rid in _seen_receipt_ids:
                sr_bad.append(f"receipt_id_missing_or_duplicate:{rid}")
            _seen_receipt_ids.add(rid)
            missing_fields = [k for k in required_fields
                              if k not in r or r.get(k) in (None, "", [])]
            if missing_fields:
                sr_bad.append(f"receipt_empty_or_missing_field:{rid}:{missing_fields[:4]}")
                continue
            if not _is_hash(r.get("raw_response_sha256")) or not _is_hash(r.get("canonical_payload_sha256")):
                sr_bad.append(f"receipt_hash_not_sha256:{rid}")
                continue
            hashes = r.get("raw_response_hashes")
            if hashes is not None and (not isinstance(hashes, list) or not hashes
                                       or not all(_is_hash(h) for h in hashes)
                                       or r["raw_response_sha256"] not in hashes):
                sr_bad.append(f"receipt_raw_hash_list_mismatch:{rid}")
                continue
            valid_receipts += 1
        expected_etf: dict[str, str] = {}
        _area_end = (results.get("counts") or {}).get("conservative_data_end_by_area") or {}
        # v482 起 ETF 数据按目标交易日 T 抓取，缓存/回执 as_of 用 target_date；
        # v481 及更早按当时实现用估值数据实际日 data_end，旧报告按旧口径复核。
        _sr_ver = C.parse_version(manifest.get("version"))
        _use_target_date = (_sr_ver is None or int(_sr_ver) >= 482)
        for row in (results.get("rows") or []):
            if _use_target_date:
                _target = str(row.get("target_date") or row.get("data_end")
                              or _area_end.get(row.get("area"))
                              or (results.get("counts") or {}).get("data_cutoff") or "")
            else:
                _target = str(row.get("data_end") or row.get("target_date")
                              or _area_end.get(row.get("area"))
                              or (results.get("counts") or {}).get("data_cutoff") or "")
            e = row.get("etf")
            if (isinstance(e, dict) and e.get("code")
                    and e.get("lifecycle_disqualified") is not True
                    and e.get("pruned") is not True
                    and e.get("verification_state") != "not_evaluated"):
                expected_etf[str(e["code"])] = _target
            for x in row.get("etfs") or []:
                if (isinstance(x, dict) and x.get("code")
                        and x.get("lifecycle_disqualified") is not True
                        and x.get("pruned") is not True
                        and x.get("verification_state") != "not_evaluated"):
                    expected_etf[str(x["code"])] = _target
        etf_codes: set[str] = set()
        domain_counts: dict[str, int] = {}
        etf_as_of_bad: list[str] = []
        for r in receipts:
            if not isinstance(r, dict):
                continue
            dom = str(r.get("domain") or "")
            domain_counts[dom] = domain_counts.get(dom, 0) + 1
            if dom == "etf_data":
                parts = str(r.get("receipt_id") or "").split(":")
                if len(parts) >= 2:
                    code = parts[1]
                    etf_codes.add(code)
                    want_target = expected_etf.get(code)
                    if want_target and str(r.get("as_of") or "") != want_target:
                        etf_as_of_bad.append(f"{code}:{r.get('as_of')}!={want_target}")
        missing_etf = sorted(set(expected_etf) - etf_codes)
        if missing_etf:
            sr_bad.append("missing_etf_receipts:" + ",".join(missing_etf[:10]))
        if etf_as_of_bad:
            sr_bad.append("etf_receipt_as_of_mismatch:" + ",".join(etf_as_of_bad[:5]))
        _claimed_cov = sr.get("coverage") if isinstance(sr.get("coverage"), dict) else {}
        _claimed_b = bool(_claimed_cov.get("candidate_b_ok"))
        _claimed_cal = bool(_claimed_cov.get("calendar_ok"))
        _b_used = any("A+B" in str(row.get("candidate_source_status") or "")
                      for row in (results.get("rows") or []))
        if _b_used and not _claimed_b:
            sr_bad.append("candidate_b_used_but_receipt_absent")
        if _claimed_b and domain_counts.get("candidate_b", 0) != 1:
            sr_bad.append("candidate_b_receipt_missing")
        if not _claimed_cal or domain_counts.get("official_calendar", 0) != 1:
            sr_bad.append("calendar_receipt_missing_or_invalid")
        computed_cov = {
            "etf_required": len(expected_etf), "etf_receipts": len(set(expected_etf) & etf_codes),
            "etf_missing": missing_etf, "candidate_b_ok": _claimed_b,
            "calendar_ok": _claimed_cal, "receipts_total": len(receipts),
            "receipts_with_all_required_fields": valid_receipts,
            "all_required_fields": valid_receipts == len(receipts),
        }
        for _k, _v in computed_cov.items():
            if _claimed_cov.get(_k) != _v:
                sr_bad.append(f"coverage_{_k}_mismatch")
        _check(checks, "p1a.normalized_receipts",
               not sr_bad and (bool(expected_etf)
                               or not any((row.get("etf") or row.get("etfs"))
                                          for row in (results.get("rows") or []))),
               **({"bad": sr_bad[:20]} if sr_bad else {}))
        ctx.setdefault("coverage", {})["source_receipts"] = {
            "required": len(expected_etf), "covered": len(set(expected_etf) & etf_codes),
            "receipts_total": len(receipts),
            "candidate_b_ok": _claimed_b, "calendar_ok": _claimed_cal,
            "uncovered": missing_etf[:50],
            "scope": "etf_data+candidate_b+official_calendar normalized receipts; not full raw HTTP trace",
        }
    except Exception as exc:  # noqa: BLE001
        _check(checks, "p1a.normalized_receipts", False, error=f"{type(exc).__name__}: {exc}")

    # v464 P1a-raw：真实逐请求 HTTP 原始回执（wire bytes 归档 + 逐域覆盖）。
    # 门禁版本取自已签 manifest.version（缺失/非法按 GATE_VERSION_MAX），不读可被删除的 VERSION。
    _ver = C.gate_version(manifest)
    if _ver >= 464:
        try:
            import p1a_raw_receipts as PR
            pr_rel = next((str(a.get("path")) for a in (manifest.get("artifacts") or [])
                           if a.get("role") == "atlas/p1a_raw_receipts.json"), "")
            pr_raw = blobs.get(pr_rel) if pr_rel else None
            if pr_raw is None and pr_rel:
                _prp = root / pr_rel
                pr_raw = _prp.read_bytes() if _prp.is_file() else None
            pr = json.loads((pr_raw or b"{}").decode("utf-8"))
            _sr_obj = None
            _sr_rel = next((str(a.get("path")) for a in (manifest.get("artifacts") or [])
                            if a.get("role") == "atlas/source_receipts.json"), "")
            if _sr_rel:
                _srb = blobs.get(_sr_rel)
                if _srb is None and (root / _sr_rel).is_file():
                    _srb = (root / _sr_rel).read_bytes()
                if _srb:
                    _sr_obj = json.loads(_srb.decode("utf-8"))
            pr_bad = PR.verify_ledger(root, pr, _sr_obj)
            _check(checks, "p1a.raw_receipts", not pr_bad,
                   **({"bad": pr_bad[:20]} if pr_bad else {}))
            _pc = pr.get("coverage") if isinstance(pr.get("coverage"), dict) else {}
            ctx.setdefault("coverage", {})["raw_receipts"] = {
                "complete": bool(_pc.get("p1a_complete")),
                "transactions": pr.get("transaction_count"),
                "success_receipts": pr.get("success_receipts"),
                "failed_attempts": pr.get("failed_attempts"),
                "domains": {k: {"required": (v or {}).get("required"), "covered": (v or {}).get("covered")}
                            for k, v in (pr.get("domains") or {}).items() if isinstance(v, dict)},
            }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "p1a.raw_receipts", False, error=f"{type(exc).__name__}: {exc}")
    # v465 P1a-raw archive manifest：raw 归档自身的长期可验证索引（Merkle 根 + 逐文件哈希/字节），
    # 必须作为受管工件进入 generation manifest/seal；VERSION<465 显式跳过以兼容旧报告/夹具。
    if _ver >= 465:
        try:
            import p1a_raw_receipts as PR
            am_bad: list[str] = []

            def _role_blob(role: str) -> tuple[dict[str, Any] | None, bytes | None]:
                art = next((a for a in (manifest.get("artifacts") or [])
                            if isinstance(a, dict) and a.get("role") == role), None)
                if not isinstance(art, dict):
                    return None, None
                rel = str(art.get("path") or "")
                data = blobs.get(rel) if rel else None
                if data is None and rel:
                    p = C.safe_relpath(root, rel)
                    data = p.read_bytes() if p is not None and p.is_file() else None
                return art, data

            am_art, am_bytes = _role_blob("atlas/" + PR.ARCHIVE_MANIFEST_NAME)
            am_ok = isinstance(am_art, dict) and am_bytes is not None
            if am_art is None:
                am_bad.append("archive_manifest_artifact_missing")
            elif am_bytes is None:
                am_bad.append("archive_manifest_artifact_file_missing")
            elif len(am_bytes) != am_art.get("bytes") or C.sha256_bytes(am_bytes) != am_art.get("sha256"):
                am_ok = False
                am_bad.append("archive_manifest_artifact_hash_mismatch")
            pr_art, pr_bytes = _role_blob("atlas/p1a_raw_receipts.json")
            pr_ok = isinstance(pr_art, dict) and pr_bytes is not None
            if pr_art is None:
                pr_ok = False
                am_bad.append("raw_receipts_artifact_missing")
            elif pr_bytes is None:
                pr_ok = False
                am_bad.append("raw_receipts_artifact_file_missing")
            elif len(pr_bytes) != pr_art.get("bytes") or C.sha256_bytes(pr_bytes) != pr_art.get("sha256"):
                pr_ok = False
                am_bad.append("raw_receipts_artifact_hash_mismatch")
            am: Any = {}
            pr: Any = {}
            if am_ok:
                try:
                    am = json.loads(am_bytes.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    am_ok = False
                    am_bad.append(f"archive_manifest_parse_error:{type(exc).__name__}")
            if pr_ok:
                try:
                    pr = json.loads(pr_bytes.decode("utf-8"))
                except Exception as exc:  # noqa: BLE001
                    pr_ok = False
                    am_bad.append(f"raw_receipts_parse_error:{type(exc).__name__}")
            if am_ok and pr_ok:
                am_bad.extend(PR.verify_archive_manifest(root, pr, am))
                # v470 M3：trace_canonical_hash 不能只信索引自报。用归档内的
                # transactions-*.jsonl / p1a_transactions.json 重算 canonical hash
                # 与事务数，必须与 ledger 一致（否则篡改 trace 索引/日志可躲过审计）。
                if isinstance(pr, dict) and isinstance(am, dict):
                    _tr_dir = PR.resolve_archive_dir(root, pr.get("archive_rel"))
                    if _tr_dir is None:
                        am_bad.append("trace_archive_missing")
                    else:
                        am_bad.extend(PR.verify_trace_canonical(_tr_dir, pr))
            _check(checks, "p1a.raw_archive_manifest", not am_bad,
                   **({"bad": am_bad[:20]} if am_bad else {}))
            if not am_bad:
                ctx.setdefault("coverage", {})["raw_archive_manifest"] = {
                    "required_from_version": 465,
                    "schema": am.get("schema"),
                    "archive_rel": am.get("archive_rel"),
                    "entry_count": am.get("entry_count"),
                    "merkle_root": am.get("merkle_root"),
                    "ledger_canonical_payload_sha256": am.get("ledger_canonical_payload_sha256"),
                }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "p1a.raw_archive_manifest", False, error=f"{type(exc).__name__}: {exc}")
    else:
        _check(checks, "p1a.raw_archive_manifest", True, skipped=True,
               reason=f"VERSION={_ver} < 465; raw archive manifest not required")
    # 落盘签发前最后再核对磁盘实际字节仍等于受审快照（审计期间 TOCTOU / 审计后写入）。
    # v465: official calendar raw HTTP provenance + deterministic rebuild + day-by-day compare.
    if _ver >= 465:
        try:
            import calendar_provenance as CP
            _cal_rel = next((str(a.get("path") or "") for a in (manifest.get("artifacts") or [])
                             if isinstance(a, dict) and a.get("role") == "atlas/calendar_provenance_report.json"), "")
            _cal_p = C.safe_relpath(root, _cal_rel) if _cal_rel else None
            _cal_bad: list[str] = []
            _cal_rep_obj: dict[str, Any] = {}
            if _cal_p is None or not _cal_p.is_file():
                # v470 B2：VERSION>=465 必须提供日历 provenance；缺工件即失败，不再 skipped ok。
                _cal_bad.append("calendar_provenance_report_missing")
            else:
                _pr_rel = next((str(a.get("path") or "") for a in (manifest.get("artifacts") or [])
                                if isinstance(a, dict) and a.get("role") == "atlas/p1a_raw_receipts.json"), "")
                _pr_p = C.safe_relpath(root, _pr_rel) if _pr_rel else None
                _pr_obj = json.loads(_pr_p.read_text(encoding="utf-8")) if _pr_p and _pr_p.is_file() else {}
                import p1a_raw_receipts as _PR
                _tdir = _PR.resolve_archive_dir(root, _pr_obj.get("archive_rel"))
                if _tdir is None:
                    _cal_bad.append("calendar_provenance_trace_archive_missing")
                _cv = CP.verify_calendar_provenance(root / "market_calendar.json", _cal_p, trace_dir=_tdir)
                if _cv.get("verified") is not True:
                    _cal_bad.extend([str(x) for x in (_cv.get("failures") or ["calendar_provenance_not_verified"])][:15])
                _cal_rep_obj = json.loads(_cal_p.read_text(encoding="utf-8"))
                _cal_led = _pr_obj.get("calendar_provenance") if isinstance(_pr_obj.get("calendar_provenance"), dict) else {}
                if _cal_led.get("verified") is not True:
                    _cal_bad.append("calendar_provenance_ledger_not_verified")
                if _cal_led.get("report_file_sha256") != C.sha256_file(_cal_p):
                    _cal_bad.append("calendar_provenance_ledger_report_hash_mismatch")
                if _cal_led.get("report_canonical_payload_sha256") != _cal_rep_obj.get("canonical_payload_sha256"):
                    _cal_bad.append("calendar_provenance_ledger_canonical_mismatch")
                if _cal_led.get("calendar_canonical_sha256") != _cal_rep_obj.get("calendar_canonical_sha256"):
                    _cal_bad.append("calendar_provenance_ledger_calendar_hash_mismatch")
                _led_sources = [{"role": s.get("role"), "url": s.get("url"),
                                 "raw_sha256": (s.get("fetch") or {}).get("raw_sha256"),
                                 "http_status": (s.get("fetch") or {}).get("http_status"),
                                 "ok": bool((s.get("fetch") or {}).get("ok")),
                                 "reused": bool((s.get("fetch") or {}).get("reused")),
                                 "failure_tolerated": bool(s.get("failure_tolerated"))}
                                for s in (_cal_rep_obj.get("sources") or [])
                                if isinstance(s, dict) and s.get("optional") is not True]
                if _cal_led.get("sources") != _led_sources:
                    _cal_bad.append("calendar_provenance_ledger_sources_mismatch")
                _optional_now = CP.public_optional_sources(_cal_rep_obj)
                if _cal_led.get("optional_sources", []) != _optional_now:
                    _cal_bad.append("calendar_provenance_ledger_optional_sources_mismatch")
                _tolerated_now = CP.public_tolerated_sources(_cal_rep_obj)
                if _cal_led.get("tolerated_sources", []) != _tolerated_now:
                    _cal_bad.append("calendar_provenance_ledger_tolerated_sources_mismatch")
                try:
                    import historical_archive_reuse as _HAR
                    _reused_now = _HAR.public_reused_sources(_cal_rep_obj)
                except Exception as _reuse_audit_exc:  # noqa: BLE001
                    _reused_now = []
                    _cal_bad.append(f"reuse_summary_error:{type(_reuse_audit_exc).__name__}")
                if _cal_led.get("reused_sources", []) != _reused_now:
                    _cal_bad.append("calendar_provenance_ledger_reused_sources_mismatch")
            _check(checks, "calendar.provenance", not _cal_bad,
                   **({"bad": _cal_bad[:20]} if _cal_bad else {}))
            if not _cal_bad:
                ctx.setdefault("coverage", {})["calendar_provenance"] = {
                    "verified": True, "rule_version": _cal_rep_obj.get("rule_version"),
                    "parser_version": _cal_rep_obj.get("parser_version"),
                    "calendar_canonical_sha256": _cal_rep_obj.get("calendar_canonical_sha256"),
                    "report_sha256": C.sha256_file(_cal_p),
                    "evidence": _cal_rep_obj.get("evidence"),
                    "reused_sources": _cal_led.get("reused_sources", []),
                    "optional_sources": _cal_led.get("optional_sources", []),
                    "tolerated_sources": _cal_led.get("tolerated_sources", []),
                    "warnings": (_cal_rep_obj.get("verification") or {}).get("warnings"),
                }
        except Exception as exc:  # noqa: BLE001
            _check(checks, "calendar.provenance", False, error=f"{type(exc).__name__}: {exc}")
    # v480 通用持续授权历史留档复用：candidate_b / etf 复用回执必须逐条命中
    # 报告旁冻结的精确 raw SHA 白名单，授权哈希/范围/报告键/历史事务一致；
    # 不消费、不过期、不自动撤销。
    if _ver >= 465:
        try:
            import historical_archive_reuse as _AH
            _ah_path = out / "p1a_raw_receipts.json"
            _ah_led = json.loads(_ah_path.read_text(encoding="utf-8")) if _ah_path.is_file() else {}
            _ah_bad, _ah_cov = _AH.verify_out_dir(root, out, _ah_led)
            _check(checks, "p1a.historical_archive_reuse_authorization", not _ah_bad,
                   **({"bad": _ah_bad[:20]} if _ah_bad else {}))
            if not _ah_bad and _ah_cov:
                ctx.setdefault("coverage", {})["historical_archive_reuse_authorization"] = _ah_cov
        except Exception as exc:  # noqa: BLE001
            _check(checks, "p1a.historical_archive_reuse_authorization", False,
                   error=f"{type(exc).__name__}: {exc}")
    changed_final: list[str] = []
    try:
        rp2 = C.safe_relpath(root, str((manifest.get("report") or {}).get("path") or ""))
        if rp2 is None or not rp2.is_file() or C.sha256_file(rp2) != (manifest.get("report") or {}).get("sha256"):
            changed_final.append("report")
        for a in manifest.get("artifacts") or []:
            if not isinstance(a, dict):
                continue
            p2 = C.safe_relpath(root, str(a.get("path") or ""))
            if p2 is None or not p2.is_file() or C.sha256_file(p2) != a.get("sha256"):
                changed_final.append(str(a.get("path")))
        if C.sha256_file(mp) != ctx.get("manifest_sha256"):
            changed_final.append(str(ctx.get("manifest_rel")))
    except Exception as exc:  # noqa: BLE001
        changed_final.append(f"error:{type(exc).__name__}")
    _check(checks, "freeze.stable_final", not changed_final,
           **({"changed": changed_final[:10]} if changed_final else {}))
    return checks, ctx


def audit(root: pathlib.Path, out: pathlib.Path) -> dict[str, Any]:
    """审计并从本进程签发 seal（唯一签发入口）。"""
    root, out = root.resolve(), out.resolve()
    checks, ctx = run_checks(root, out)
    passed = bool(checks) and all(bool(c.get("ok")) for c in checks)
    manifest = ctx.get("manifest") or {}
    now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    inputs: dict[str, Any] = {
        "manifest_path": ctx.get("manifest_rel"),
        "manifest_sha256": ctx.get("manifest_sha256"),
        "report_sha256": (manifest.get("report") or {}).get("sha256"),
        "artifact_count": len(manifest.get("artifacts") or []),
        "input_snapshot_root_sha256": manifest.get("input_snapshot_root_sha256"),
        "version": manifest.get("version"),
        "build_id": manifest.get("build_id"),
        "generation_id": manifest.get("generation_id"),
    }
    report: dict[str, Any] = {
        "schema": C.SCHEMA_AUDIT,
        "auditor": C.AUDITOR_ID,
        "audit_version": C.AUDIT_VERSION,
        "generated_at": now,
        "checker_sha256": C.checker_sha256(root),
        "plan_sha256": C.plan_sha256(root),
        "inputs": inputs,
        "counts": ctx.get("counts") or {},
        "checks": checks,
        "coverage": ctx.get("coverage"),
        "passed": passed,
        "seal_issued": False,
        "limitation": "独立只读审计签发（本地/离线）；是否已锚定由发布器外部锚回执与当前序号决定。",
    }
    if not passed:
        report["schema"] = C.SCHEMA_AUDIT_FAILURE
        report["failed_checks"] = [c.get("id") for c in checks if not c.get("ok")]
        _write_failure(out, report)
        return report
    audit_bytes = C.canonical_bytes(report)
    ap = out / C.AUDIT_NAME
    if ap.exists():
        C.set_readonly(ap, False)
    ap.write_bytes(audit_bytes)
    C.set_readonly(ap, True)
    audit_sha = C.sha256_bytes(audit_bytes)
    # 最终 seal：artifacts = 生产器清单条目 + 清单自身（角色稳定）。
    artifacts = list(manifest.get("artifacts") or [])
    artifacts.append({
        "role": "atlas/generation_manifest.json",
        "path": ctx.get("manifest_rel"),
        "bytes": len(ctx.get("manifest_bytes") or b""),
        "sha256": ctx.get("manifest_sha256"),
    })
    artifacts.sort(key=lambda a: str(a.get("role")))
    seal = {
        "schema": C.SCHEMA_SEAL,
        "status": "complete",
        "hash_alg": "sha256",
        "issuer": {"audit_version": C.AUDIT_VERSION, "auditor": C.AUDITOR_ID,
                   "audit_report_sha256": audit_sha},
        "issued_at": now,
        "build_id": manifest.get("build_id") or "",
        "version": manifest.get("version") or "",
        "report_date": manifest.get("report_date") or ctx.get("day"),
        "data_cutoff": manifest.get("data_cutoff"),
        "targets": manifest.get("targets") or {},
        "params_hash": manifest.get("params_hash") or "",
        "generation_id": manifest.get("generation_id") or "",
        "report_key": manifest.get("report_key") or f"atlas/{ctx.get('day')}",
        "input_snapshot_root_sha256": manifest.get("input_snapshot_root_sha256"),
        "plan_sha256": report["plan_sha256"],
        "checker_sha256": report["checker_sha256"],
        "bundle_root": ".",
        "artifacts": artifacts,
        "report": manifest.get("report"),
        "embedded": manifest.get("embedded"),
        "counts": manifest.get("counts"),
        "audit_report_sha256": audit_sha,
        "audit_passed": True,
        "supersedes_seal_sha256": manifest.get("supersedes_seal_sha256"),
        "created_at": manifest.get("created_at"),
        "note": "独立审计器签发；锚定状态不由 seal 自证，由外部锚当前序号/签名回执判定。",
    }
    sp = out / C.SEAL_NAME
    tmp = out / (C.SEAL_NAME + ".tmp")
    if tmp.exists():
        C.set_readonly(tmp, False)
    tmp.write_bytes(C.canonical_bytes(seal))
    if sp.exists():
        C.set_readonly(sp, False)
    tmp.replace(sp)
    C.set_readonly(sp, True)
    report["seal_issued"] = True
    report["seal_sha256"] = C.sha256_bytes(sp.read_bytes())
    # 写回已签发状态不属于受审 audit_report 的哈希内容（上面 audit_sha 是签发前字节）。
    return report


def main(argv: list[str] | None = None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    argv = list(sys.argv[1:] if argv is None else argv)
    root = pathlib.Path(argv[0]) if len(argv) > 0 else pathlib.Path(__file__).resolve().parent
    out = pathlib.Path(argv[1]) if len(argv) > 1 else root / "reports_atlas" / dt.date.today().strftime("%Y%m%d")
    if (out / C.SEAL_NAME).is_file() and "--issue" not in argv:
        import report_verify
        detail = report_verify.verify_detail(root, out)
        print(json.dumps({"passed": bool(detail.get("ok")), "delivery_state": detail.get("delivery_state"),
                          "anchor_state": detail.get("anchor_state"),
                          "errors": detail.get("errors", [])[:10]}, ensure_ascii=False))
        return 0 if detail.get("ok") else 1
    rep = audit(root, out)
    print(json.dumps({"passed": rep["passed"],
                      "checks": [c["id"] for c in rep["checks"] if not c.get("ok")],
                      "seal_issued": rep.get("seal_issued")}, ensure_ascii=False))
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
