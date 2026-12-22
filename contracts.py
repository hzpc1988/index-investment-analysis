"""② 契约层：schema 校验 + 字段白名单 + 降级（方案 §五 L509）

本层存在的**唯一理由**是防未来函数。方案 §3.7 / Q13 明确要求：

  > ⚠️ 实测返回的 `date` 字段 == `standardDate`（报告期），≠ `reportDate`。
  > 默认取 `date` 会引入前视偏差，**契约层须强制只暴露 `reportDate`**。

所以本层对财务记录做三件事，缺一不可：
  1. 把 `date`/`standardDate`（报告期）从对外字典里**删除**，只留 `reportDate`
  2. 校验 `reportDate` 存在且是合法日期，缺失即丢弃该条并计数
  3. 提供 `visible_as_of()` —— 给定 as-of 日期，返回当时**真正可见**的最新一条

另外两条口径也在此拦截：
  · Q13：取原始值 `t`，不取 `t_r`（`t_r` 为按最新样本重算的回溯值，含幸存者偏差）
  · §3.8：财务起点各指数不同，不得假设统一起点

本层**不做任何计算**，只做形状与可见性的把关。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Sequence

import financial_fields

# ---------------------------------------------------------------- 异常

class ContractError(RuntimeError):
    """数据形状不符合契约。出现即视为上游实现有错，不得静默吞掉。"""


class FutureDataError(ContractError):
    """检测到 as-of 之后才可见的数据——前视偏差。"""


# ---------------------------------------------------------------- 日频估值

#: §3.1 / Q17：估值口径当前只用 mcw
ALLOWED_VALUATION = frozenset({"pe_ttm.mcw", "pb.mcw", "ps_ttm.mcw"})
ALLOWED_PRICE = frozenset({"cp"})
ALLOWED_TOTAL_RETURN = frozenset({"r_cp"})
#: §3.5.3 / Q27：`mc` **只用于算除数项**（Δln(cp) − Δln(mc)），
#: 不作收益参考指标（Q28），不作归因左端（Q26）。
ALLOWED_OTHER = frozenset({"dyr.mcw", "mc"})

ALLOWED_DAILY = ALLOWED_VALUATION | ALLOWED_PRICE | ALLOWED_TOTAL_RETURN | ALLOWED_OTHER

#: 财务字段白名单按 area 唯一决定（见 financial_fields）；旧 A/港字段不在其中。
ALLOWED_FIN_BY_AREA = {
    area: financial_fields.allowed_fin_paths(area) for area in financial_fields.AREAS
}


def parse_date(value: Any) -> dt.date | None:
    """把 'YYYY-MM-DD' / 'YYYY-MM-DDTHH:MM:SS.sssZ' / date 统一成 date。

    返回 None 表示无法解析。**不抛异常**——上游脏数据要计数后在报告里显示，
    而不是让整份分析崩掉。
    """
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value).strip()
    if not s:
        return None
    # 理杏仁时间戳形如 2026-10-16T00:00:00.000Z
    head = s[:10]
    try:
        return dt.date.fromisoformat(head)
    except ValueError:
        return None


# ---------------------------------------------------------------- 日频记录

@dataclass(frozen=True)
class DailyPoint:
    """一个交易日的行情+估值。字段名即计算用名，不再暴露原始键。"""

    date: dt.date
    cp: float | None = None
    r_cp: float | None = None
    pe: float | None = None      # pe_ttm.mcw
    pb: float | None = None      # pb.mcw
    ps: float | None = None      # ps_ttm.mcw
    dyr: float | None = None     # dyr.mcw
    #: 总市值。**只用于 §3.5.3 除数项**（cp 与 mc 脱钩的差额）；
    #: 不得作归因左端（Q26），不得作收益参考指标（Q28）。
    mc: float | None = None

    def value(self, key: str) -> float | None:
        return getattr(self, key, None)


def normalize_daily(rows: Iterable[Mapping[str, Any]], *, code: str = "") -> list[DailyPoint]:
    """把理杏仁 fundamental 接口的原始行规整成 DailyPoint，按日期升序、去重。

    规则：
      · 未知字段一律**拒绝**（Q17/Q18 定了唯一字段集，多出来说明口径跑偏）
      · 缺 `date` 的行丢弃并计数
      · 同日重复保留**最后一条**（分片重叠去重，D7）
    """
    out: dict[dt.date, DailyPoint] = {}
    dropped = 0
    unknown: set[str] = set()

    for row in rows:
        if not isinstance(row, Mapping):
            dropped += 1
            continue
        d = parse_date(row.get("date"))
        if d is None:
            dropped += 1
            continue
        for k in row:
            if k in ("date", "stockCode"):
                continue
            if k not in ALLOWED_DAILY:
                unknown.add(k)

        def num(k: str) -> float | None:
            v = row.get(k)
            if v is None or v == "":
                return None
            try:
                f = float(v)
            except (TypeError, ValueError):
                return None
            # 只过滤 NaN/inf；不臆测厂商哨兵。
            if f != f or f in (float("inf"), float("-inf")):
                return None
            return f

        def valuation_num(k: str) -> float | None:
            v = num(k)
            # PE/PB/PS=0 对估值倍数无经济含义，按缺失处理；负值原样保留。
            return None if v == 0 else v

        out[d] = DailyPoint(
            date=d,
            cp=num("cp"),
            r_cp=num("r_cp"),
            pe=valuation_num("pe_ttm.mcw"),
            pb=valuation_num("pb.mcw"),
            ps=valuation_num("ps_ttm.mcw"),
            dyr=num("dyr.mcw"),
            mc=num("mc"),
        )

    if unknown:
        raise ContractError(
            f"[{code}] 出现方案未定义的行情字段 {sorted(unknown)}；"
            f"允许集 {sorted(ALLOWED_DAILY)}（Q17/Q18）"
        )
    if dropped and not out:
        raise ContractError(f"[{code}] 全部 {dropped} 行缺合法 date，无法使用")

    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------- 财务记录

@dataclass(frozen=True)
class FinPoint:
    """一条**已披露**的财务记录。

    `visible_from` 就是 `reportDate`——这是本类唯一的可见性依据。
    构造时 `date`/`standardDate` 已被删除，物理上无法误用。
    """

    period: dt.date            # 报告期（standardDate），仅用于展示「这是哪一期」
    visible_from: dt.date      # 实际披露日（reportDate），**唯一可见性判据**
    #: 财报净利润 TTM 原值：按 area 映射（A/港为归母普通股净利润TTM，见 financial_fields）
    np_ttm: float | None = None
    #: 财报权益时点原值：按 area 映射（A=归母普通股权益合计；HK=归母股东及其他
    #: 权益持有者权益合计，宽口径待核；US 维持既有规则/受控 toe 回退）
    equity: float | None = None
    #: 营业总收入 TTM 原值
    revenue_ttm: float | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)
    report_type: str | None = None     # 原始披露报告类型（annual_report/interim_report 等）

    def value(self, key: str) -> float | None:
        return getattr(self, key, None)


def _dig(obj: Any, path: Sequence[str]) -> Any:
    """按 financial_fields 给出的点分路径取值（如 `q.ps.toi.ttm`）。"""
    cur = obj
    for seg in path:
        if not isinstance(cur, Mapping) or seg not in cur:
            return None
        cur = cur[seg]
    return cur


def normalize_fin(
    rows: Iterable[Mapping[str, Any]],
    *,
    code: str = "",
    area: str,
) -> tuple[list[FinPoint], dict[str, int]]:
    """规整财务记录，按 `reportDate` 升序。

    返回 (记录列表, 统计计数)。计数用于报告披露「丢了多少、为什么丢」。

    关键动作（§3.7 / Q13）：
      · 只用 `reportDate` 作为可见性；`date` == `standardDate` 是报告期，绝不可用
      · 取 `t` 不取 `t_r`；本函数只按 financial_fields 的 area 映射取值，
        `_r` 变体与旧 A/港字段物理上取不到
    """
    area = financial_fields.normalize_area(area)
    paths = {
        metric: financial_fields.paths_for(area, metric)
        for metric in financial_fields.METRICS
    }
    allowed = financial_fields.allowed_fin_paths(area)
    stats = {"total": 0, "no_report_date": 0, "no_period": 0, "kept": 0, "dup": 0}
    out: dict[tuple[dt.date, dt.date], FinPoint] = {}

    for row in rows:
        if not isinstance(row, Mapping):
            continue
        stats["total"] += 1

        # ① 可见性只能来自 reportDate
        visible = parse_date(row.get("reportDate"))
        if visible is None:
            stats["no_report_date"] += 1
            continue
        period = parse_date(row.get("standardDate")) or parse_date(row.get("date"))
        if period is None:
            stats["no_period"] += 1
            continue

        # ② 按 area 的字段白名单与优先级逐个取，取不到即 None
        def fin_path(key: str) -> float | None:
            if not any(key == a for a in allowed):
                return None
            v = _dig(row, key.split("."))
            if v is None:
                return None
            try:
                f = float(v)
            except (TypeError, ValueError):
                return None
            if f != f or f in (float("inf"), float("-inf")):
                return None
            return f

        def fin(metric: str) -> tuple[float | None, str | None]:
            for path in paths[metric]:
                value = fin_path(path)
                if value is not None:
                    return value, path
            return None, None

        np_ttm, np_path = fin("PE")
        equity, equity_path = fin("PB")
        revenue, revenue_path = fin("PS")

        if np_ttm is None and equity is None and revenue is None:
            continue

        k = (visible, period)
        if k in out:
            stats["dup"] += 1
        raw: dict[str, Any] = {
            "area": area,
            "np_ttm_field": np_path,
            "equity_field": equity_path,
            "revenue_ttm_field": revenue_path,
            "has_us_fallback": (area == "us" and equity_path == "q.bs.toe.t"),
        }
        out[k] = FinPoint(
            period=period, visible_from=visible,
            np_ttm=np_ttm, equity=equity, revenue_ttm=revenue,
            report_type=str(row.get("reportType") or row.get("report_type") or "") or None,
            raw=raw,
        )

    records = [out[k] for k in sorted(out, key=lambda x: (x[0], x[1]))]
    stats["kept"] = len(records)
    return records, stats


# ---------------------------------------------------------------- 可见性

def visible_as_of(records: Sequence[FinPoint], as_of: dt.date) -> FinPoint | None:
    """返回 `as_of` 当日**真正可见**的最新一期财务记录（§3.7 / Q13）。

    判据是 `visible_from <= as_of`，**不是** `period <= as_of`。
    二者可能差 4 个月（年报次年 4 月底才披露）。

    同一报告期存在原版与后续重述/修订时，先在各报告期内取最早披露的原版，
    再在截至 `as_of` 可见的原版中取最新一期；后来重述不能覆盖初版。

    这就是「所有财务取值必须走的唯一入口」——绕过它即引入前视偏差。
    """
    by_period: dict[dt.date, FinPoint] = {}
    for r in records:
        if r.visible_from > as_of:
            continue
        cur = by_period.get(r.period)
        if cur is None or r.visible_from < cur.visible_from:
            by_period[r.period] = r
    best: FinPoint | None = None
    for r in by_period.values():
        if best is None or (r.visible_from, r.period) > (best.visible_from, best.period):
            best = r
    return best


def assert_no_lookahead(records: Sequence[FinPoint], as_of: dt.date) -> None:
    """自检：确认没有 `visible_from > as_of` 的记录被误用。"""
    bad = [r for r in records if r.visible_from > as_of]
    if bad:
        raise FutureDataError(
            f"as_of={as_of} 时存在 {len(bad)} 条未来可见记录，最早 "
            f"{min(r.visible_from for r in bad)} —— 前视偏差"
        )


def fin_stats_summary(records: Sequence[FinPoint]) -> dict[str, Any]:
    """财务数据可用性摘要，供报告「数据不足」段落使用（§六 失败降级）。"""
    if not records:
        return {"count": 0, "first_period": None, "last_period": None,
                "first_visible": None, "last_visible": None, "quarters": 0}
    periods = sorted({r.period for r in records})
    return {
        "count": len(records),
        "first_period": periods[0].isoformat(),
        "last_period": periods[-1].isoformat(),
        "first_visible": min(r.visible_from for r in records).isoformat(),
        "last_visible": max(r.visible_from for r in records).isoformat(),
        # §3.8：季频，暖机 20 季。这里只数**不同报告期**，不去重日频
        "quarters": len(periods),
    }
