# -*- coding: utf-8 -*-
"""v3.0 P1b 的离线纯规则：来源对账、单源权限、空值语义、候选并集与交易日历。

本模块只依赖 Python 标准库，不联网、不读缓存、不写文件。它定义下游数据层
应共享的判定规则；拿到真实数据后，由调用方把观察记录传入这些函数。

主要接口
--------
``nav_match(a, b, precision=4)``
    共同披露精度 quantize 后严格相等。不是 1e-4 容差比较。
``price_match(a, b, tick='0.001')``
    按证券最小报价单位 quantize 后严格相等。
``volume_match(a, b, *, unit_a, unit_b, lot_size=100, tolerance_min_units=1,
min_unit='share')``
    统一换算为份额后比较；默认最多允许 1 份额差，传
    ``tolerance_min_units=0`` 可要求精确相等。
``field_status`` / ``diagnose_field``
    ``ok / single_source / conflict / source_error / missing / stale /
    invalid``。一源有效、另一源报错时主状态是 ``single_source``，错误源在
    ``diagnose_field(...).error_sources``；全部源报错才是 ``source_error``。
``single_source_allowed`` / ``no_etf_rejection_allowed``
    按字段与用途（selected/rejected/no_etf）执行单源权限矩阵。腾讯价格单独
    到达不能支撑 selected/rejected；理杏仁价格可以。候选 A 单源不得证明无 ETF。
``empty_status``
    按域区分 ``verified_empty / empty_pending / missing``。时序发布型字段的
    空响应不是“该证券永不存在”的证据。
``candidate_union`` / ``unmapped_funds``
    A∪B 并集、仅在单源出现的候选标记、历史 as_of 的上市/存续/跟踪关系
    point-in-time 筛选；拿不到 PIT 证据时保留并标 ``pit_unverified_codes``。
``OfficialCalendar`` / ``calendar_status`` / ``trading_day_lag`` /
``freshness_status``
    官方完整交易日历覆盖期内才判断开市/休市和交易日 lag；覆盖外返回
    ``calendar_unverified``。日频官方字段统一 T/T-1/T-2：价格/成交量、份额、
    官方净值（境内与 QDII 统一）的最大交易日 lag 均为 2。

设计与边界
----------
* 本模块只定义规则，不做网络取数、不生成来源日期、不代替官方公告。
* 数值由 ``Decimal`` 处理；输入 float 时只通过 ``str(float)`` 进入，不直接
  在二进制浮点上做阈值或容差比较。
* ``nav_match``/``price_match`` 对缺失、非有限、非正数返回 ``False``，不把
  “两边都坏”当成匹配；precision/tick 等规则参数非法时抛 ``ValueError``。
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

__all__ = [
    "OK",
    "SINGLE_SOURCE",
    "CONFLICT",
    "SOURCE_ERROR",
    "MISSING",
    "STALE",
    "INVALID",
    "UNVERIFIED",
    "FRESH",
    "VERIFIED_EMPTY",
    "EMPTY_PENDING",
    "CALENDAR_OPEN",
    "CALENDAR_CLOSED",
    "CALENDAR_UNVERIFIED",
    "DOMAIN_SHARES",
    "DOMAIN_NAV",
    "DOMAIN_PRICE",
    "DOMAIN_VOLUME",
    "DOMAIN_FEE",
    "DOMAIN_CANDIDATES",
    "DOMAIN_CALENDAR",
    "EXCHANGE_SHARES",
    "FUND_MANAGER_NAV",
    "EASTMONEY_NAV",
    "LIXINGER_NAV",
    "LIXINGER_PRICE",
    "TENCENT_PRICE",
    "EXCHANGE_EOD",
    "FUND_CONTRACT",
    "EASTMONEY_FEE",
    "LIXINGER_TRACKING",
    "INDEPENDENT_PRODUCTS",
    "EXCHANGE_MASTER",
    "SourceReading",
    "FieldDiagnosis",
    "SingleSourceRule",
    "SINGLE_SOURCE_RULES",
    "CandidateRecord",
    "CandidateUnion",
    "OfficialCalendar",
    "nav_match",
    "price_match",
    "volume_match",
    "normalize_volume",
    "field_status",
    "diagnose_field",
    "single_source_allowed",
    "no_etf_rejection_allowed",
    "empty_status",
    "candidate_union",
    "unmapped_funds",
    "calendar_status",
    "trading_day_lag",
    "max_lag_for",
    "freshness_status",
]

# ---------------------------------------------------------------- 状态常量

OK = "ok"
SINGLE_SOURCE = "single_source"
CONFLICT = "conflict"
SOURCE_ERROR = "source_error"
MISSING = "missing"
STALE = "stale"
INVALID = "invalid"
UNVERIFIED = "unverified"
FRESH = "fresh"

VERIFIED_EMPTY = "verified_empty"
EMPTY_PENDING = "empty_pending"

CALENDAR_OPEN = "open"
CALENDAR_CLOSED = "closed"
CALENDAR_UNVERIFIED = "calendar_unverified"

DOMAIN_SHARES = "shares"
DOMAIN_NAV = "nav"
DOMAIN_PRICE = "price"
DOMAIN_VOLUME = "volume"
DOMAIN_FEE = "fee"
DOMAIN_CANDIDATES = "candidates"
DOMAIN_CALENDAR = "calendar"

_DOMAIN_ALIASES = {
    "share": DOMAIN_SHARES,
    "shares": DOMAIN_SHARES,
    "net_value": DOMAIN_NAV,
    "nav": DOMAIN_NAV,
    "price": DOMAIN_PRICE,
    "close": DOMAIN_PRICE,
    "volume": DOMAIN_VOLUME,
    "vol": DOMAIN_VOLUME,
    "fee": DOMAIN_FEE,
    "fees": DOMAIN_FEE,
    "candidate": DOMAIN_CANDIDATES,
    "candidates": DOMAIN_CANDIDATES,
    "tracking_fund": DOMAIN_CANDIDATES,
    "calendar": DOMAIN_CALENDAR,
    "listing": "listing",
    "enumeration": "enumeration",
}


def _normalize_domain(domain: str) -> str:
    key = str(domain).strip().lower().replace("-", "_")
    got = _DOMAIN_ALIASES.get(key)
    if got is None:
        raise ValueError(f"未知字段域：{domain!r}")
    return got


# ---------------------------------------------------------------- Decimal


def _to_decimal(value: Any) -> Decimal | None:
    """把字符串/整数/Decimal/float 转为有限 Decimal；bool 与缺失不算数值。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        d = value
    else:
        try:
            d = Decimal(str(value).strip()) if isinstance(value, str) else Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    return d if d.is_finite() else None


def _precision_unit(precision: int) -> Decimal:
    if isinstance(precision, bool) or not isinstance(precision, int):
        raise ValueError("precision 必须是整数位")
    if precision < 0 or precision > 18:
        raise ValueError("precision 必须在 0..18 之间")
    return Decimal(1).scaleb(-precision)


def _quantize_tick(value: Decimal, tick: Decimal) -> Decimal | None:
    try:
        return (value / tick).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * tick
    except (InvalidOperation, ZeroDivisionError):
        return None


def nav_match(a: Any, b: Any, precision: int = 4) -> bool:
    """NAV 两源同日对账：共同精度 quantize 后严格相等。

    4 位披露精度下先各自按 ``ROUND_HALF_UP`` 量化到 0.0001，再比较 Decimal。
    例：``1.23454``/``1.23456`` 相差 2e-5 但量化后是 1.2345/1.2346，返回
    ``False``。缺失、非有限、小于等于 0 或坏参数不构成匹配。
    """
    unit = _precision_unit(precision)
    da, db = _to_decimal(a), _to_decimal(b)
    if da is None or db is None or da <= 0 or db <= 0:
        return False
    try:
        qa = da.quantize(unit, rounding=ROUND_HALF_UP)
        qb = db.quantize(unit, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return False
    return qa == qb


def _parse_tick(tick: Any) -> Decimal:
    d = _to_decimal(tick)
    if d is None or d <= 0:
        raise ValueError(f"tick 必须是有限正数：{tick!r}")
    return d


def price_match(a: Any, b: Any, tick: Any = "0.001") -> bool:
    """价格两源同日对账：按证券 tick 量化后严格相等。

    tick 应来自证券主数据；0.001 仅为 A 股 ETF 常用默认值。量化后相差一个
    tick 也是不相等（这是对账，不是价格容差）。缺失/非正/非有限返回 False。
    """
    tick_d = _parse_tick(tick)
    da, db = _to_decimal(a), _to_decimal(b)
    if da is None or db is None or da <= 0 or db <= 0:
        return False
    qa, qb = _quantize_tick(da, tick_d), _quantize_tick(db, tick_d)
    return qa is not None and qb is not None and qa == qb


# ---------------------------------------------------------------- 成交量


_SHARE_UNITS = frozenset({"share", "shares", "份", "股", "unit"})
_LOT_UNITS = frozenset({"lot", "lots", "手"})


def _lot_size(unit: str, lot_size: Any = 100) -> Decimal:
    key = str(unit).strip().lower()
    if key in _SHARE_UNITS:
        return Decimal(1)
    if key in _LOT_UNITS:
        size = _to_decimal(lot_size)
        if size is None or size <= 0:
            raise ValueError(f"lot_size 必须是有限正数：{lot_size!r}")
        return size
    raise ValueError(f"未知成交量单位：{unit!r}（支持 share/份、lot/手）")


def normalize_volume(value: Any, unit: str = "share", *,
                     lot_size: Any = 100) -> Decimal | None:
    """把成交量转为标准“份额”；未知单位/坏 lot_size 抛 ValueError，坏值返回 None。"""
    factor = _lot_size(unit, lot_size)
    d = _to_decimal(value)
    if d is None or d < 0:
        return None
    return d * factor


def volume_match(a: Any, b: Any, *, unit_a: str = "share", unit_b: str = "share",
                 lot_size: Any = 100, tolerance_min_units: Any = 1,
                 min_unit: str = "share") -> bool:
    """成交量两源同单位对账：精确相等或最多 N 个最小单位。

    默认 ``tolerance_min_units=1`` 且 ``min_unit='share'``：统一为份额后最多
    差 1 份；``tolerance_min_units=0`` 要求严格相等；``min_unit='lot'`` 时
    一个最小单位等于 ``lot_size`` 份。单位必须显式传入，不做数字的隐式猜测。
    """
    tol = _to_decimal(tolerance_min_units)
    if tol is None or tol < 0:
        raise ValueError(f"tolerance_min_units 必须是非负有限数：{tolerance_min_units!r}")
    # 校验 lot_size，即使两边都给 share 时也尽早暴露配置错误。
    lot = _to_decimal(lot_size)
    if lot is None or lot <= 0:
        raise ValueError(f"lot_size 必须是有限正数：{lot_size!r}")
    min_factor = _lot_size(min_unit, lot_size)
    va = normalize_volume(a, unit_a, lot_size=lot_size)
    vb = normalize_volume(b, unit_b, lot_size=lot_size)
    if va is None or vb is None:
        return False
    return abs(va - vb) <= tol * min_factor


# ---------------------------------------------------------------- 字段状态

_READING_STATES = frozenset({"ok", "error", "missing", "invalid", "stale"})


@dataclass(frozen=True)
class SourceReading:
    """某字段来自一个来源的观察值。"""

    source: str
    value: Any = None
    state: str = "ok"


@dataclass(frozen=True)
class FieldDiagnosis:
    """多源字段诊断结果；保留各失败原因，避免把一种失败误报成另一种。"""

    status: str
    valid_sources: tuple[str, ...] = ()
    error_sources: tuple[str, ...] = ()
    invalid_sources: tuple[str, ...] = ()
    stale_sources: tuple[str, ...] = ()
    missing_sources: tuple[str, ...] = ()

    @property
    def has_source_error(self) -> bool:
        return bool(self.error_sources)


def _coerce_reading(item: Any) -> SourceReading:
    if isinstance(item, SourceReading):
        source, value, state = item.source, item.value, item.state
    elif isinstance(item, Mapping):
        if "source" not in item:
            raise ValueError("来源观察记录缺少 source")
        source = item.get("source")
        value = item.get("value")
        state = item.get("state", "ok")
    elif isinstance(item, (tuple, list)) and len(item) in (2, 3):
        source, value = item[0], item[1]
        state = item[2] if len(item) == 3 else "ok"
    else:
        raise TypeError("来源观察须为 SourceReading、mapping 或 (source, value[, state])")
    if source is None or str(source).strip() == "":
        raise ValueError("来源标识不能为空")
    st = str(state).strip().lower()
    if st not in _READING_STATES:
        raise ValueError(f"未知来源观察状态：{state!r}")
    if st == "ok" and value is None:
        st = "missing"
    return SourceReading(source=str(source), value=value, state=st)


def diagnose_field(observations: Iterable[Any], *,
                   matcher: Callable[[Any, Any], bool] | None = None
                   ) -> FieldDiagnosis:
    """诊断一个字段的多源读数。

    规则：
    * ≥2 个有效源：全部按 matcher 相等 → ok，否则 conflict；
    * 恰 1 个有效源：single_source（其他源若是 error，在 error_sources 中
      保留，不能把它说成 conflict）；
    * 0 个有效源：按 error > invalid > stale > missing 的优先级给出状态。
    * matcher 缺省是严格 ``==``；数值型字段应传入 nav_match/price_match 或
      已做单位换算的比较函数。
    """
    readings = [_coerce_reading(item) for item in observations]
    valid: list[SourceReading] = []
    errors: list[str] = []
    invalids: list[str] = []
    stales: list[str] = []
    missings: list[str] = []
    for r in readings:
        if r.state == "ok":
            valid.append(r)
        elif r.state == "error":
            errors.append(r.source)
        elif r.state == "invalid":
            invalids.append(r.source)
        elif r.state == "stale":
            stales.append(r.source)
        else:
            missings.append(r.source)

    compare = matcher if matcher is not None else (lambda x, y: x == y)
    if len(valid) >= 2:
        first = valid[0].value
        equal = all(bool(compare(first, r.value)) for r in valid[1:])
        status = OK if equal else CONFLICT
    elif len(valid) == 1:
        status = SINGLE_SOURCE
    elif errors:
        status = SOURCE_ERROR
    elif invalids:
        status = INVALID
    elif stales:
        status = STALE
    else:
        status = MISSING
    return FieldDiagnosis(
        status=status,
        valid_sources=tuple(r.source for r in valid),
        error_sources=tuple(errors),
        invalid_sources=tuple(invalids),
        stale_sources=tuple(stales),
        missing_sources=tuple(missings),
    )


def field_status(observations: Iterable[Any], *,
                 matcher: Callable[[Any, Any], bool] | None = None) -> str:
    """``diagnose_field`` 的状态字符串快捷入口。"""
    return diagnose_field(observations, matcher=matcher).status


# ---------------------------------------------------------------- 单源权限


@dataclass(frozen=True)
class SingleSourceRule:
    """一个字段来源在“单源到达”时能支撑哪些用途。"""

    allowed: bool = True
    can_select: bool = True
    can_reject: bool = True
    can_no_etf: bool = False
    live_only: bool = False


# 规范来源名。调用方应优先使用这些名字；为接入现有 rec，少量别名在下面兼容。
EXCHANGE_SHARES = "exchange"
FUND_MANAGER_NAV = "fund_manager"
EASTMONEY_NAV = "eastmoney_lsjz"
LIXINGER_NAV = "lixinger_net_value"
LIXINGER_PRICE = "lixinger_price"
TENCENT_PRICE = "tencent_price"
EXCHANGE_EOD = "exchange_eod"
FUND_CONTRACT = "fund_contract"
EASTMONEY_FEE = "eastmoney_fee"
LIXINGER_TRACKING = "lixinger_tracking"
INDEPENDENT_PRODUCTS = "independent_product_list"
EXCHANGE_MASTER = "exchange_master"

SINGLE_SOURCE_RULES: dict[tuple[str, str], SingleSourceRule] = {
    (DOMAIN_SHARES, EXCHANGE_SHARES): SingleSourceRule(),
    (DOMAIN_SHARES, "sse"): SingleSourceRule(),
    (DOMAIN_SHARES, "szse"): SingleSourceRule(),
    # 管理人公告为法律权威；两个日常镜像在另一镜像缺失时允许作为单源使用。
    (DOMAIN_NAV, FUND_MANAGER_NAV): SingleSourceRule(),
    (DOMAIN_NAV, EASTMONEY_NAV): SingleSourceRule(),
    (DOMAIN_NAV, LIXINGER_NAV): SingleSourceRule(),
    # 价格：理杏仁为运营主源；腾讯是 fallback，单独不能支撑任何硬决策。
    (DOMAIN_PRICE, EXCHANGE_EOD): SingleSourceRule(),
    (DOMAIN_PRICE, LIXINGER_PRICE): SingleSourceRule(),
    (DOMAIN_PRICE, TENCENT_PRICE): SingleSourceRule(can_select=False, can_reject=False),
    (DOMAIN_VOLUME, EXCHANGE_EOD): SingleSourceRule(),
    (DOMAIN_VOLUME, LIXINGER_PRICE): SingleSourceRule(),
    (DOMAIN_VOLUME, TENCENT_PRICE): SingleSourceRule(can_select=False, can_reject=False),
    # 费率只进入成本/入选；从来不由费率单独产生“否决”。东财无生效日页面仅
    # live 快照可用；有生效日（历史台账）时不受 live_only 限制。
    (DOMAIN_FEE, FUND_CONTRACT): SingleSourceRule(can_reject=False),
    (DOMAIN_FEE, EASTMONEY_FEE): SingleSourceRule(can_reject=False, live_only=True),
    # 候选列表：单源可以用于发现候选，但不能证明不存在 ETF。B 也须独立源，
    # 不能单独宣称“全部无 ETF”；否决无 ETF 须 A+B 都确认。
    (DOMAIN_CANDIDATES, LIXINGER_TRACKING): SingleSourceRule(
        can_select=True, can_reject=False, can_no_etf=False),
    (DOMAIN_CANDIDATES, INDEPENDENT_PRODUCTS): SingleSourceRule(
        can_select=True, can_reject=False, can_no_etf=False),
    # 交易所名录仅校验类型/上市存在性，不做 index→fund 映射的决策源。
    (DOMAIN_CANDIDATES, EXCHANGE_MASTER): SingleSourceRule(
        can_select=False, can_reject=False, can_no_etf=False),
}

_SOURCE_ALIASES = {
    "exchange": EXCHANGE_SHARES,
    "exchange_shares": EXCHANGE_SHARES,
    "shares_exchange": EXCHANGE_SHARES,
    "sse": "sse",
    "szse": "szse",
    "manager": FUND_MANAGER_NAV,
    "manager_nav": FUND_MANAGER_NAV,
    "fund_manager": FUND_MANAGER_NAV,
    "fund_manager_nav": FUND_MANAGER_NAV,
    "eastmoney_nav": EASTMONEY_NAV,
    "eastmoney_lsjz": EASTMONEY_NAV,
    "lixinger_nav": LIXINGER_NAV,
    "lixinger_net_value": LIXINGER_NAV,
    "lixinger_price": LIXINGER_PRICE,
    "lixinger_candlestick": LIXINGER_PRICE,
    "tencent": TENCENT_PRICE,
    "tencent_price": TENCENT_PRICE,
    "tencent_day": TENCENT_PRICE,
    "exchange_eod": EXCHANGE_EOD,
    "fund_contract": FUND_CONTRACT,
    "eastmoney_fee": EASTMONEY_FEE,
    "eastmoney_page": EASTMONEY_FEE,
    "lixinger_tracking": LIXINGER_TRACKING,
    "candidate_a": LIXINGER_TRACKING,
    "independent_product_list": INDEPENDENT_PRODUCTS,
    "candidate_b": INDEPENDENT_PRODUCTS,
    "exchange_master": EXCHANGE_MASTER,
}


def _normalize_source(source: str) -> str | None:
    key = str(source).strip().lower().replace("-", "_")
    return _SOURCE_ALIASES.get(key)


def single_source_allowed(domain: str, source: str, *,
                          decision: str | None = None, live: bool = False,
                          has_effective_date: bool = False) -> bool:
    """查询单源权限矩阵。

    ``decision`` 取 ``None / 'selected' / 'rejected' / 'no_etf'``。传 None
    只问该来源在单源下能否作为证据使用；硬决策必须传具体用途。未知来源
    一律 fail-closed 为 False。东财费率快照需 ``live=True`` 或已提供
    ``has_effective_date=True``；腾讯价格/成交量即使允许展示，也不能单源
    selected/rejected。
    """
    try:
        d = _normalize_domain(domain)
    except ValueError:
        return False
    s = _normalize_source(source)
    if s is None:
        return False
    rule = SINGLE_SOURCE_RULES.get((d, s))
    if rule is None or not rule.allowed:
        return False
    if rule.live_only and not (live or has_effective_date):
        return False
    if decision is None:
        return True
    key = str(decision).strip().lower()
    if key == "selected":
        return bool(rule.can_select)
    if key == "rejected":
        return bool(rule.can_reject)
    if key == "no_etf":
        return bool(rule.can_no_etf)
    raise ValueError(f"未知单源用途：{decision!r}")


def no_etf_rejection_allowed(confirmed_sources: Iterable[str]) -> bool:
    """候选无 ETF 的否决须至少由两个独立候选源都确认（当前为 A+B）。"""
    got = {_normalize_source(s) for s in confirmed_sources}
    return {LIXINGER_TRACKING, INDEPENDENT_PRODUCTS}.issubset(got)


# ---------------------------------------------------------------- 空值语义

_ENUMERATION_DOMAINS = frozenset({"candidates", "listing", "enumeration"})
_PERSISTENT_VALUE_DOMAINS = frozenset({
    DOMAIN_SHARES, DOMAIN_NAV, DOMAIN_PRICE, DOMAIN_VOLUME, DOMAIN_FEE,
    DOMAIN_CALENDAR,
})


def empty_status(domain: str, *, complete: bool = True, confirmed: bool = False,
                 publication_pending: bool = False) -> str:
    """按数据域解释“空结果”。

    * 份额/净值/价格/成交量/费率是时序值域：空结果是 missing 或
      empty_pending（未到披露窗口），不能是 verified_empty。
    * 候选/名录等枚举域：只有 complete 且 confirmed（必需来源全确认）才
      ``verified_empty``；仅单源或未确认 → ``empty_pending``，不能判无 ETF。
    * 响应不完整（截断/坏页）一律 missing，不缓存为有效空结果。
    """
    d = _normalize_domain(domain)
    if d == DOMAIN_CANDIDATES or d in _ENUMERATION_DOMAINS:
        if not complete:
            return MISSING
        if publication_pending:
            return EMPTY_PENDING
        return VERIFIED_EMPTY if confirmed else EMPTY_PENDING
    if d in _PERSISTENT_VALUE_DOMAINS:
        if not complete:
            return MISSING
        return EMPTY_PENDING if publication_pending else MISSING
    raise ValueError(f"未知空值域：{domain!r}")


# ---------------------------------------------------------------- 候选并集 / PIT


def _as_date(value: Any) -> dt.date | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value).strip()[:10])
    except (TypeError, ValueError):
        return None


def _require_date(value: Any, field_name: str) -> dt.date:
    d = _as_date(value)
    if d is None:
        raise ValueError(f"{field_name} 不是合法日期：{value!r}")
    return d


@dataclass(frozen=True)
class CandidateRecord:
    """一个候选基金记录。日期是 point-in-time 约束；None 表示证据缺失。"""

    code: str
    listing_date: dt.date | None = None
    delist_date: dt.date | None = None
    tracking_valid_from: dt.date | None = None
    tracking_valid_to: dt.date | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "code", str(self.code))
        for name in ("listing_date", "delist_date",
                     "tracking_valid_from", "tracking_valid_to"):
            object.__setattr__(self, name, _as_date(getattr(self, name)))


@dataclass(frozen=True)
class CandidateUnion:
    """候选 A∪B 的并集结果。"""

    raw_codes: tuple[str, ...]
    codes: tuple[str, ...]
    a_only: tuple[str, ...]
    b_only: tuple[str, ...]
    both: tuple[str, ...]
    excluded_by_pit: tuple[str, ...]
    pit_unverified_codes: tuple[str, ...]
    candidate_unverified_codes: tuple[str, ...]

    @property
    def candidate_unverified(self) -> bool:
        return bool(self.candidate_unverified_codes)

    @property
    def historical_candidate_unverified(self) -> bool:
        return bool(self.pit_unverified_codes)


def _pick(mapping: Mapping[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in mapping and mapping[k] not in (None, ""):
            return mapping[k]
    return None


def _coerce_candidate(item: Any) -> CandidateRecord:
    if isinstance(item, CandidateRecord):
        return item
    if isinstance(item, str):
        return CandidateRecord(item)
    if isinstance(item, Mapping):
        code = _pick(item, "code", "fund_code", "fundCode", "stockCode")
        if code is None:
            raise ValueError("候选记录缺少 code")
        return CandidateRecord(
            code=str(code),
            listing_date=_pick(item, "listing_date", "listed_from", "list_date"),
            delist_date=_pick(item, "delist_date", "delisted_on", "delisted_date"),
            tracking_valid_from=_pick(item, "tracking_valid_from", "valid_from"),
            tracking_valid_to=_pick(item, "tracking_valid_to", "valid_to"),
        )
    raise TypeError("候选须为 code 字符串、mapping 或 CandidateRecord")


def _candidate_map(items: Any) -> dict[str, CandidateRecord]:
    if items is None:
        return {}
    out: dict[str, CandidateRecord] = {}
    if isinstance(items, Mapping):
        pairs = list(items.items())
        for code, payload in pairs:
            if isinstance(payload, CandidateRecord):
                rec = payload
                if rec.code != str(code):
                    rec = replace(rec, code=str(code))
            elif isinstance(payload, Mapping):
                d = dict(payload)
                d.setdefault("code", code)
                rec = _coerce_candidate(d)
            elif payload is None or isinstance(payload, bool):
                rec = CandidateRecord(str(code))
            else:
                rec = CandidateRecord(str(code))
            old = out.get(rec.code)
            if old is not None and old != rec:
                raise ValueError(f"同一候选源的重复 {rec.code} 记录冲突")
            out[rec.code] = rec
        return out
    for item in items:
        rec = _coerce_candidate(item)
        old = out.get(rec.code)
        if old is not None and old != rec:
            raise ValueError(f"同一候选源的重复 {rec.code} 记录冲突")
        out[rec.code] = rec
    return out


def _active_on(rec: CandidateRecord, as_of: dt.date) -> bool | None:
    """True=有完整 PIT 证据证明当日有效；False=明确不在存续/跟踪期；None=缺证据。"""
    if rec.listing_date is not None and rec.listing_date > as_of:
        return False
    if rec.delist_date is not None and rec.delist_date <= as_of:
        return False
    if rec.tracking_valid_from is not None and rec.tracking_valid_from > as_of:
        return False
    if rec.tracking_valid_to is not None and rec.tracking_valid_to <= as_of:
        return False
    if rec.listing_date is not None and rec.tracking_valid_from is not None:
        return True
    return None


def candidate_union(a: Any, b: Any, *, as_of: Any = None) -> CandidateUnion:
    """候选 A∪B：不丢单源候选；可选历史 as_of 做 PIT 限制。

    * 只在 A 或只在 B 出现的代码保留，并在 candidate_unverified_codes 中列明。
    * 传 ``as_of`` 时，任一源有明确上市日晚于 as_of、退市日不晚于 as_of 或
      跟踪关系尚未生效/已结束时，若所有已知记录均如此则剔除到
      excluded_by_pit。没法证明有效或记录间矛盾的候选保留，但列入
      pit_unverified_codes；不把缺证据当不存在。
    * 无 ``as_of`` 时不做 PIT capping，也不产生 pit_unverified。
    """
    amap, bmap = _candidate_map(a), _candidate_map(b)
    raw = sorted(set(amap) | set(bmap))
    cutoff = _require_date(as_of, "as_of") if as_of is not None else None
    eligible: list[str] = []
    excluded: list[str] = []
    pit_unverified: list[str] = []
    for code in raw:
        recs: list[CandidateRecord] = []
        if code in amap:
            recs.append(amap[code])
        if code in bmap:
            recs.append(bmap[code])
        if cutoff is None:
            eligible.append(code)
            continue
        states = [_active_on(r, cutoff) for r in recs]
        if states and all(s is False for s in states):
            excluded.append(code)
            continue
        eligible.append(code)
        if not (any(s is True for s in states) and not any(s is False for s in states)):
            pit_unverified.append(code)
    a_set, b_set = set(amap), set(bmap)
    eligible_set = set(eligible)
    both = sorted(eligible_set & a_set & b_set)
    a_only = sorted((eligible_set & a_set) - b_set)
    b_only = sorted((eligible_set & b_set) - a_set)
    single_source_codes = sorted(set(a_only) | set(b_only))
    return CandidateUnion(
        raw_codes=tuple(raw),
        codes=tuple(eligible),
        a_only=tuple(a_only),
        b_only=tuple(b_only),
        both=tuple(both),
        excluded_by_pit=tuple(excluded),
        pit_unverified_codes=tuple(sorted(pit_unverified)),
        candidate_unverified_codes=tuple(single_source_codes),
    )


def _fund_code(item: Any) -> str | None:
    if isinstance(item, CandidateRecord):
        return item.code
    if isinstance(item, str):
        return item.strip() or None
    if isinstance(item, Mapping):
        code = _pick(item, "code", "fund_code", "fundCode", "stockCode")
        return str(code) if code not in (None, "") else None
    return str(item) if item is not None else None


def _fund_codes(items: Any) -> set[str]:
    if items is None:
        return set()
    if isinstance(items, Mapping):
        return {str(k) for k in items}
    out: set[str] = set()
    for item in items:
        code = _fund_code(item)
        if code:
            out.add(code)
    return out


def unmapped_funds(exchange_master: Any, mapped_funds: Any) -> tuple[str, ...]:
    """交易所 ETF 名录中尚未被任何指数跟踪映射覆盖的代码（排序）。"""
    return tuple(sorted(_fund_codes(exchange_master) - _fund_codes(mapped_funds)))


# ---------------------------------------------------------------- 官方日历


@dataclass(frozen=True)
class OfficialCalendar:
    """交易所官方交易日程的已核验覆盖。

    ``open_dates`` 必须是覆盖期内的全部开市日期（含半日市），而不是仅有
    休市日列表；覆盖外日期不能判断 open/closed。所有日期由调用方从官方
    年度公告/文件装载，并保留来源与 hash（本模块不抓取）。
    """

    open_dates: frozenset[dt.date]
    coverage_start: dt.date
    coverage_end: dt.date
    market: str = ""
    source: str = "official"

    def __post_init__(self) -> None:
        start = _require_date(self.coverage_start, "coverage_start")
        end = _require_date(self.coverage_end, "coverage_end")
        if start > end:
            raise ValueError("coverage_start 不得晚于 coverage_end")
        dates = frozenset(_require_date(d, "open_dates item") for d in self.open_dates)
        object.__setattr__(self, "coverage_start", start)
        object.__setattr__(self, "coverage_end", end)
        object.__setattr__(self, "open_dates", dates)


def calendar_status(target: Any, calendar: OfficialCalendar) -> str:
    """目标日在官方覆盖外→calendar_unverified；覆盖内按官方 open_dates 判开/休。"""
    d = _require_date(target, "target")
    if d < calendar.coverage_start or d > calendar.coverage_end:
        return CALENDAR_UNVERIFIED
    return CALENDAR_OPEN if d in calendar.open_dates else CALENDAR_CLOSED


def trading_day_lag(data_date: Any, expected_date: Any,
                    calendar: OfficialCalendar) -> int | None:
    """从 data_date 到 expected_date 之间经过的官方开市日数。

    例：周五数据、周一 expected → 1；跨周末/休市不按自然日。无法计算
    （日期缺失/反向/越出官方覆盖/expected 非开市日）返回 None。
    """
    data = _as_date(data_date)
    expected = _as_date(expected_date)
    if data is None or expected is None or data > expected:
        return None
    if data < calendar.coverage_start or expected > calendar.coverage_end:
        return None
    if expected not in calendar.open_dates:
        return None
    if data == expected:
        return 0
    return sum(1 for d in calendar.open_dates if data < d <= expected)


def max_lag_for(kind: str, *, qdii: bool = False) -> int:
    """日频官方字段统一 T/T-1/T-2：price/volume/shares/nav 最大交易日 lag 均为 2。

    第 6 轮最终理解：境内官方净值与 QDII 统一、正式日度份额不再限制 1 个交易日；
    ``qdii`` 参数保留仅为兼容旧调用方，不再改变上限。
    """
    try:
        k = _normalize_domain(kind)
    except ValueError as exc:
        raise ValueError(f"未知 freshness 字段：{kind!r}") from exc
    if k == DOMAIN_PRICE or k == DOMAIN_VOLUME:
        return 2
    if k == DOMAIN_SHARES:
        return 2
    if k == DOMAIN_NAV:
        return 2
    raise ValueError(f"字段 {kind!r} 不是时序新鲜度域")


def freshness_status(kind: str, data_date: Any, expected_date: Any,
                     calendar: OfficialCalendar, *, qdii: bool = False) -> str:
    """判断观察日期是否落在该字段允许的官方交易日 lag 内。

    返回 ``fresh / stale / missing / invalid / calendar_unverified``。
    日期超出官方覆盖或 expected 不是官方开市日时不能判 stale/fresh。
    """
    allowed = max_lag_for(kind, qdii=qdii)
    data = _as_date(data_date)
    expected = _as_date(expected_date)
    if data is None or expected is None:
        return MISSING
    if data > expected:
        return INVALID
    if (data < calendar.coverage_start or expected > calendar.coverage_end
            or expected not in calendar.open_dates):
        return CALENDAR_UNVERIFIED
    lag = trading_day_lag(data, expected, calendar)
    if lag is None:
        return CALENDAR_UNVERIFIED
    return FRESH if lag <= allowed else STALE
