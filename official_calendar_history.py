# -*- coding: utf-8 -*-
"""Official historical A/H market-calendar evidence and independent verification.

This module is deliberately independent of the production calendar selection in
``valuation_window``. It stores a frozen, hash-pinned evidence bundle under
``official_evidence/calendar_history/`` and compares that evidence with the
current production ``valuation_window.market_open`` behaviour.

Evidence classes
----------------
* ``official_website_original``: an official exchange / government web document
  (HTML or PDF) saved as raw bytes under the evidence directory.
* ``official_publication``: an official exchange yearbook / fact book PDF.
* ``multi_source_official``: more than one official source is required (for
  example an annual holiday notice plus a later temporary-closure notice).

The public API is:

* ``verify_evidence(...)`` - offline fail-closed check of raw/text hashes,
  parsed results, yearly coverage, the saved report and its production
  conclusions.
* ``official_open_days(area, year)`` - actual full-day-open official dates.
* ``build_verification_report(...)`` - rebuild the deterministic report from
  the frozen evidence and current production code/calendar inputs.

Important scope notes
---------------------
* ``official_open_days`` is an "any session exists" day set. Half-day trading
  days and days with an intraday weather interruption remain open days. Only
  full-day temporary closures are subtracted.
* A-share 1998-2003, 2005-2009 and 2011 evidence comes from official SZSE
  yearbooks. 2004, 2010 and 2012-2027 come from official exchange notices
  (the 2004 notice is preserved on the official Shenzhen government portal).
* v486 extends the HK official history to 1990-2027: 1990-2004 use the HKEX
  AOI daily-closing archive (with an explicit date-label correction table),
  2005-2011 and 2014 use the Fact Book daily index-closing table, and
  2012-2013 and 2015-2027 use official calendars/schedules. All HK 1990-2027
  production dates must use ``hk_official_history``; 2028+ is uncovered.
  ``evidence_complete`` remains the formal-annual-calendar completeness flag.
  HK years also carry ``evidence_basis``: 1990-2011 and 2014 are
  ``official_daily_record`` (with ``daily_open_days_verified=true`` and
  ``evidence_complete=false``); 2012-2013 and 2015-2027 are
  ``official_annual_schedule`` (with ``evidence_complete=true`` and
  ``daily_open_days_verified=false``). The two evidence dimensions are never
  conflated.
* The frozen benchmark JSON is the production proxy *input* (000001 / HSI
  observation dates), not official calendar evidence. It is stored separately
  so the comparison can be reproduced offline; it is not counted as an official
  source.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import html as html_lib
import json
import os
import pathlib
import re
import sys
from typing import Any, Iterable, Mapping, Sequence

BASE = pathlib.Path(__file__).resolve().parent
EVIDENCE_DIR = BASE / "official_evidence" / "calendar_history"
MANIFEST_NAME = "manifest.json"
BENCHMARK_NAME = "benchmarks.json"
REPORT_NAME = "verification_report.json"
EVIDENCE_REF_NAME = "calendar_history_ref.json"
EVIDENCE_CACHE_SCHEMA = "iia-official-calendar-history-cache/1"

SCHEMA = "iia-official-calendar-history/2"
REPORT_SCHEMA = "iia-official-calendar-history-report/2"
BENCHMARK_SCHEMA = "iia-calendar-history-production-benchmarks/1"

ALLOWED_EVIDENCE_LEVELS = frozenset({
    "official_website_original",
    "official_publication",
    "multi_source_official",
})

# v486: both the old pending-HSI-repair and production-unavailable policy sets
# are empty. Every HK 1990-2027 year is comparable against official history.
# The formal-annual-calendar completeness flag is independent from the new
# daily_open_days_verified flag, so a raw-schedule gap never erases the
# official daily actual-trading record.
HK_PENDING_HSI_REPAIR_YEARS = frozenset()
HK_PRODUCTION_UNAVAILABLE_YEARS = frozenset()
OFFICIAL_VERIFIED_STATUS = "official_verified"
PENDING_HSI_STATUS = "pending_hsi_repair"
PRODUCTION_UNAVAILABLE_STATUS = "production_unavailable"
PRODUCTION_DIFFERS_STATUS = "production_differs"
PRODUCTION_SOURCE_MISMATCH_STATUS = "production_source_mismatch"
EVIDENCE_PARTIAL_STATUS = "evidence_partial"

CN_MONTHS = ["一月", "二月", "三月", "四月", "五月", "六月",
             "七月", "八月", "九月", "十月", "十一月", "十二月"]
HK_MONTHS = ["January", "February", "March", "April", "May", "June",
             "July", "August", "September", "October", "November", "December"]

_CN_DATE_RE = re.compile(
    r"(?:(?P<y>\d{4})年)?\s*(?P<m>\d{1,2})月\s*(?P<d>\d{1,2})日"
    r"(?:\s*[（(][^）)]*[）)])?"
)
_CN_RANGE_RE = re.compile(r"至|—|－|-|到|~")

_HK_LEGACY_LINE_RE = re.compile(
    r"^\s*(\d{1,2})/(\d{1,2})\s*[-–—]\s*(.+)$"
)
_HK_SCHEDULE_LINE_RE = re.compile(
    r"(?m)^\s*(\d{1,2})\s+([A-Z][a-z]+)\s+(\d{4})\b"
)
_HK_PAGE_EVENT_RE = re.compile(
    r'"name":"(.*?)","description":"(.*?)","startdate":"(\d{4}-\d{2}-\d{2})",'
    r'"enddate":"(\d{4}-\d{2}-\d{2})".*?"activityIcon":"(.*?)",'
    r'"holidayIcon":"(.*?)","datestring":"(.*?)"'
)


class EvidenceError(RuntimeError):
    """The evidence bundle or its verification conclusion is invalid."""


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _canonical_sha256(obj: Any) -> str:
    return _sha256_bytes(_canonical_json(obj).encode("utf-8"))


def _read_json(path: pathlib.Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _as_date(value: Any) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(str(value or "")[:10])
    except (TypeError, ValueError):
        return None


def _year_days(year: int) -> list[dt.date]:
    start, end = dt.date(year, 1, 1), dt.date(year, 12, 31)
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


def _weekdays_in(year: int) -> set[dt.date]:
    return {d for d in _year_days(year) if d.weekday() < 5}


def _sorted_iso(values: Iterable[dt.date]) -> list[str]:
    return [d.isoformat() for d in sorted(set(values))]


def _resolve_inside(root: pathlib.Path, relative: str) -> pathlib.Path:
    if not isinstance(relative, str) or not relative or pathlib.Path(relative).is_absolute():
        raise EvidenceError(f"invalid relative evidence path: {relative!r}")
    target = (root / relative).resolve()
    root_resolved = root.resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise EvidenceError(f"evidence path escapes bundle: {relative!r}") from exc
    return target


def normalize_html(raw: bytes) -> str:
    """Official HTML -> visible text; deterministic and offline reproducible."""
    text: str
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", "replace")
    text = re.sub(r"<script\b.*?</script>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<style\b.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# parsers used both when building and when verifying
# ---------------------------------------------------------------------------
def parse_cn_notice_closures(text: str, target_year: int) -> list[dt.date]:
    """Extract closure dates from an A-share annual/special holiday notice.

    Only the clause preceding each ``休市`` occurrence is inspected. This is
    intentional: a clause such as ``1月1日休市，1月2日起照常开市`` must not
    mark the reopening date as closed. Weekend-only mentions such as
    ``另外，...为周末休市`` are harmless because the caller filters to weekdays.
    """
    found: set[dt.date] = set()
    for match in re.finditer("休市", text):
        start = max(text.rfind("。", 0, match.start()),
                    text.rfind("；", 0, match.start()))
        chunk = text[start + 1:match.start()]
        tokens = list(_CN_DATE_RE.finditer(chunk))
        i = 0
        while i < len(tokens):
            a = tokens[i]
            sy = int(a.group("y") or target_year)
            sm, sd = int(a.group("m")), int(a.group("d"))
            try:
                d1 = dt.date(sy, sm, sd)
            except ValueError:
                i += 1
                continue
            if i + 1 < len(tokens):
                b = tokens[i + 1]
                between = chunk[a.end():b.start()]
                between = re.sub(r"[（(][^）)]*[）)]", "", between)
                if _CN_RANGE_RE.search(between):
                    ey = int(b.group("y") or sy)
                    em, ed = int(b.group("m")), int(b.group("d"))
                    if b.group("y") is None and em < sm:
                        ey = sy + 1
                    try:
                        d2 = dt.date(ey, em, ed)
                    except ValueError:
                        d2 = d1
                    cur = d1
                    while cur <= d2:
                        found.add(cur)
                        cur += dt.timedelta(days=1)
                    i += 2
                    continue
            found.add(d1)
            i += 1
    return sorted(found)


def parse_hk_legacy_calendar_text(text: str, year: int) -> list[dt.date]:
    found: set[dt.date] = set()
    for line in text.splitlines():
        m = _HK_LEGACY_LINE_RE.match(line)
        if not m:
            continue
        try:
            found.add(dt.date(year, int(m.group(2)), int(m.group(1))))
        except ValueError:
            continue
    return sorted(found)


def parse_hk_annual_schedule_text(text: str, year: int) -> list[dt.date]:
    """Parse an HKEX annual holiday-schedule PDF text extraction.

    Half-day / non-settlement rows after "The following ..." are excluded: they
    are trading days, not full-day closures. Page 2 holiday continuations that
    appear before that note (e.g. 27 December 2022) are retained.
    """
    found: set[dt.date] = set()
    pages = text.split("\n\f\n")
    for page in pages:
        cut = len(page)
        for m in re.finditer(
                r"(?i)the following (?:business |trading )?days?", page):
            cut = min(cut, m.start())
        page = page[:cut]
        for m in _HK_SCHEDULE_LINE_RE.finditer(page):
            month = m.group(2)
            if month not in HK_MONTHS:
                continue
            try:
                found.add(dt.date(int(m.group(3)), HK_MONTHS.index(month) + 1,
                                  int(m.group(1))))
            except ValueError:
                continue
    return sorted(found)


def parse_hk_calendar_page_events(raw: bytes, year: int) -> list[dict[str, str]]:
    """Extract official HKEX Calendar public-holiday events from page HTML."""
    text = raw.decode("utf-8", "ignore")
    events: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in _HK_PAGE_EVENT_RE.finditer(text):
        name, desc, start, end, _activity, icon, _datestring = m.groups()
        if icon != "HongKongPublicHolidays" or not start.startswith(str(year)):
            continue
        key = (start, name)
        if key in seen:
            continue
        seen.add(key)
        events.append({"date": start, "name": name, "description": desc})
    return sorted(events, key=lambda e: (e["date"], e["name"]))


def parse_hk_aoi_daily_dates(
    raw: bytes,
    *,
    year_range: tuple[int, int],
    corrections: Sequence[Mapping[str, Any]] = (),
) -> dict[int, list[dt.date]]:
    """Parse HKEX AOI daily-closing HTML into corrected open dates by year.

    The official page is a human-readable archive and contains a few visibly
    misprinted date labels. Corrections are accepted only when explicitly
    registered in the source record and must match both the printed label and
    the printed value. Every registered correction must be consumed, and the
    corrected sequence must be strictly increasing and contain only weekdays.
    A previously unseen anomaly is rejected rather than silently repaired.
    """
    if not isinstance(year_range, (tuple, list)) or len(year_range) != 2:
        raise EvidenceError("AOI source year_range must be [first, last]")
    first_year, last_year = int(year_range[0]), int(year_range[1])
    corr_map: dict[tuple[str, int], tuple[str, dt.date]] = {}
    for item in corrections or []:
        if not isinstance(item, Mapping):
            raise EvidenceError("AOI date correction must be an object")
        raw_date = str(item.get("raw_date") or "").strip()
        corrected = _as_date(item.get("corrected_date"))
        value = str(item.get("value") or "").strip()
        try:
            occurrence = int(item.get("occurrence") or 1)
        except (TypeError, ValueError) as exc:
            raise EvidenceError(f"bad AOI correction occurrence: {item!r}") from exc
        if not re.fullmatch(r"\d{4}/\d{2}/\d{2}", raw_date) or corrected is None or not value:
            raise EvidenceError(f"bad AOI date correction: {item!r}")
        key = (raw_date, occurrence)
        if key in corr_map:
            raise EvidenceError(f"duplicate AOI date correction key: {key!r}")
        corr_map[key] = (value, corrected)

    text = raw.decode("utf-8", "replace")
    rows: list[tuple[str, str]] = []
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, flags=re.S | re.I):
        cells = [
            html_lib.unescape(re.sub(r"<[^>]+>", "", c)).strip()
            for c in re.findall(r"<td\b[^>]*>(.*?)</td>", tr, flags=re.S | re.I)
        ]
        if len(cells) >= 2 and re.fullmatch(r"\d{4}/\d{2}/\d{2}", cells[0]):
            if not re.fullmatch(r"\d+(?:\.\d+)?", cells[1]):
                raise EvidenceError(
                    f"AOI row {cells[0]!r} has a non-numeric value {cells[1]!r}"
                )
            rows.append((cells[0], cells[1]))
    if not rows:
        raise EvidenceError("AOI daily-closing HTML has no date/value rows")

    occurrences: dict[str, int] = {}
    used_corrections: set[tuple[str, int]] = set()
    dates: list[dt.date] = []
    for raw_date, value in rows:
        occurrence = occurrences.get(raw_date, 0) + 1
        occurrences[raw_date] = occurrence
        key = (raw_date, occurrence)
        if key in corr_map:
            expected_value, d = corr_map[key]
            if value != expected_value:
                raise EvidenceError(
                    f"AOI correction {key!r} expected value {expected_value!r}, "
                    f"got {value!r}"
                )
            used_corrections.add(key)
        else:
            try:
                d = dt.date.fromisoformat(raw_date.replace("/", "-"))
            except ValueError as exc:
                raise EvidenceError(f"bad AOI date label {raw_date!r}") from exc
        if d.year < first_year or d.year > last_year:
            raise EvidenceError(
                f"AOI date {d} is outside the source year range "
                f"{first_year}-{last_year}"
            )
        if d.weekday() >= 5:
            raise EvidenceError(f"AOI date is not a weekday: {d}")
        if dates and d <= dates[-1]:
            raise EvidenceError(
                f"AOI dates are not strictly increasing at {d} after {dates[-1]}"
            )
        dates.append(d)
    unused = sorted(set(corr_map) - used_corrections)
    if unused:
        raise EvidenceError(f"AOI corrections were not exercised: {unused}")
    out: dict[int, list[dt.date]] = {}
    for d in dates:
        out.setdefault(d.year, []).append(d)
    return out


def parse_hk_factbook_daily_dates(text: str, year: int) -> list[dt.date]:
    """Parse a HKEX Fact Book daily index closing table into trading dates.

    The table is a 31-day x 12-month matrix with an en dash on non-trading
    days. Both positive index levels and half-day sessions are open days.
    Missing rows or non-numeric table anomalies are rejected.
    """
    heading = re.search(
        rf"Hang Seng [Ii]ndex, daily closing \({int(year)}\)", text
    )
    if heading is None:
        raise EvidenceError(f"Fact Book daily HSI table not found for {year}")
    start = heading.end()
    next_table = re.search(r"[\w&\s/]{0,80}daily closing \(", text[start:])
    end = start + (next_table.start() if next_table else 8000)
    end = min(end, start + 12000)
    window = text[start:end]
    months = ["jan", "feb", "mar", "apr", "may", "jun",
              "jul", "aug", "sep", "oct", "nov", "dec"]
    tokens = re.findall(r"[–—−-]|\d+(?:\.\d+)?|[A-Za-z][A-Za-z/&\-]*", window)
    lowered = [t.lower() if t.lower() in months else t for t in tokens]
    pos = None
    for i in range(len(lowered) - 11):
        if lowered[i:i + 12] == months:
            pos = i + 12
            break
    if pos is None:
        raise EvidenceError(f"Fact Book daily HSI table month header missing for {year}")

    cells: dict[int, list[float | None]] = {}
    i = pos
    for day in range(1, 32):
        while i < len(lowered) and lowered[i] != str(day):
            i += 1
        if i >= len(lowered):
            raise EvidenceError(f"Fact Book daily HSI row {day} missing for {year}")
        i += 1
        vals: list[float | None] = []
        while i < len(lowered) and len(vals) < 12:
            tok = lowered[i]
            i += 1
            if tok in ("–", "—", "−", "-"):
                vals.append(None)
            elif re.fullmatch(r"\d+(?:\.\d+)?", tok):
                vals.append(float(tok))
        if len(vals) != 12:
            raise EvidenceError(
                f"Fact Book daily HSI row {day} has {len(vals)} month cells for {year}"
            )
        cells[day] = vals

    dates: set[dt.date] = set()
    for day, vals in cells.items():
        for month_index, value in enumerate(vals):
            if value is None:
                continue
            try:
                d = dt.date(int(year), month_index + 1, day)
            except ValueError as exc:
                raise EvidenceError(
                    f"invalid Fact Book daily date {year}-{month_index + 1}-{day}"
                ) from exc
            if d.weekday() >= 5:
                raise EvidenceError(f"Fact Book daily table has weekend date {d}")
            dates.add(d)
    if not dates:
        raise EvidenceError(f"Fact Book daily HSI table has no dates for {year}")
    return sorted(dates)


def parse_hk_factbook_annual_counts(text: str) -> dict[int, int]:
    """Extract annual stock-market trading-day counts from a Fact Book."""
    start = text.find("Stock trading value, 1970-2020")
    if start < 0:
        raise EvidenceError("Fact Book annual stock-trading table not found")
    end = text.find("Key statistics for listed stocks", start)
    if end < 0:
        end = start + 12000
    window = text[start:end]
    pattern = re.compile(
        r"(?m)^\s*(\d{4})\s+[\d,]+\.\d{2}\s+(\d+)\s+"
        r"[\d,]+\.\d{2}\s+[\d,]+\.\d{2}\s+\d{2}/\d{2}\s+"
        r"[\d,]+\.\d{2}\s+\d{2}/\d{2}\s*$"
    )
    counts = {int(m.group(1)): int(m.group(2)) for m in pattern.finditer(window)}
    if not counts:
        raise EvidenceError("Fact Book annual trading-day counts not parsed")
    return counts


# ---------------------------------------------------------------------------
# loading / basic schema
# ---------------------------------------------------------------------------
def default_manifest_path() -> pathlib.Path:
    return EVIDENCE_DIR / MANIFEST_NAME


def default_benchmark_path() -> pathlib.Path:
    return EVIDENCE_DIR / BENCHMARK_NAME


def default_report_path() -> pathlib.Path:
    return EVIDENCE_DIR / REPORT_NAME


def load_manifest(path: pathlib.Path | None = None) -> dict[str, Any]:
    p = pathlib.Path(path) if path is not None else default_manifest_path()
    obj = _read_json(p)
    if not isinstance(obj, dict) or obj.get("schema") != SCHEMA:
        raise EvidenceError(f"bad manifest schema: {obj.get('schema') if isinstance(obj, dict) else type(obj).__name__}")
    return obj


def load_benchmarks(path: pathlib.Path | None = None) -> dict[str, Any]:
    p = pathlib.Path(path) if path is not None else default_benchmark_path()
    obj = _read_json(p)
    if not isinstance(obj, dict) or obj.get("schema") != BENCHMARK_SCHEMA:
        raise EvidenceError("bad production-benchmark snapshot schema")
    for area, code in (("cn", "000001"), ("hk", "HSI")):
        item = obj.get(area)
        if not isinstance(item, dict) or item.get("code") != code:
            raise EvidenceError(f"bad benchmark snapshot for {area}")
        dates = item.get("dates")
        if not isinstance(dates, list) or not dates:
            raise EvidenceError(f"missing benchmark dates for {area}")
        if any(_as_date(x) is None for x in dates):
            raise EvidenceError(f"invalid benchmark date for {area}")
        if [x for x in dates] != sorted(set(dates)):
            raise EvidenceError(f"benchmark dates not unique/sorted for {area}")
    return obj


def official_open_days(area: str, year: int, manifest: Mapping[str, Any] | None = None) -> frozenset[dt.date]:
    m = manifest if manifest is not None else load_manifest()
    try:
        vals = m["years"][area][str(int(year))]["official_open_days"]
    except (KeyError, TypeError) as exc:
        raise KeyError(f"no official open-day evidence for {area} {year}") from exc
    return frozenset(d for d in (_as_date(x) for x in vals) if d is not None)


def coverage(area: str, manifest: Mapping[str, Any] | None = None) -> tuple[int, int] | None:
    m = manifest if manifest is not None else load_manifest()
    years = (m.get("years") or {}).get(area) or {}
    if not years:
        return None
    return min(int(y) for y in years), max(int(y) for y in years)


# ---------------------------------------------------------------------------
# production comparison (current production logic, frozen proxy inputs)
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def _registered_benchmarks(bench: Mapping[str, Any]):
    """Install the A-share benchmark fallback used by the production API.

    The frozen HSI series remains in benchmarks.json only as an audit-side
    reference; after v486 it is deliberately not registered as an HK open-day
    input. HK production must be decided solely by the official history.
    """
    import valuation_window as vw  # local import: verification remains usable for evidence-only checks

    old = dict(getattr(vw, "_BENCHMARK_OPEN", {}))
    try:
        if hasattr(vw, "_BENCHMARK_OPEN"):
            vw._BENCHMARK_OPEN.clear()
        payload: dict[str, dict[str, Any]] = {}
        for area, code in (("cn", "000001"),):
            item = bench[area]
            payload[area] = {"code": item["code"], "name": item.get("name", ""),
                             "dates": item["dates"]}
        vw.register_benchmark_open(payload)
        yield vw
    finally:
        if hasattr(vw, "_BENCHMARK_OPEN"):
            vw._BENCHMARK_OPEN.clear()
            vw._BENCHMARK_OPEN.update(old)


def _group_years(years: Iterable[int]) -> list[str]:
    vals = sorted(set(years))
    if not vals:
        return []
    out: list[str] = []
    start = prev = vals[0]
    for y in vals[1:]:
        if y == prev + 1:
            prev = y
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = y
    out.append(str(start) if start == prev else f"{start}-{prev}")
    return out


def _compare_production(manifest: Mapping[str, Any],
                        benchmarks: Mapping[str, Any],
                        derived: Mapping[str, Mapping[int, set[dt.date]]],
                        evidence_dir: pathlib.Path,
                        policy: Mapping[str, Any]) -> dict[str, Any]:
    """Run the independent production comparison.

    ``derived`` maps market -> year -> official actual open-day set (the
    closure-recomputed values, not the unchecked manifest list).
    """
    years_in_manifest = manifest.get("years") or {}
    with _registered_benchmarks(benchmarks) as vw:
        markets: dict[str, Any] = {}
        for area, area_years in years_in_manifest.items():
            area_out: dict[str, Any] = {}
            for ys in sorted(area_years, key=int):
                y = int(ys)
                official = derived[area][y]
                bm_dates = {d for d in (_as_date(x) for x in benchmarks[area]["dates"])
                            if d is not None and d.year == y}
                comparable = True
                reason = ""
                diff_list: list[dict[str, Any]] = []
                source_counts: dict[str, int] = {}
                if comparable:
                    for d in _year_days(y):
                        got, src = vw.market_open_state(area, d)
                        source_counts[src] = source_counts.get(src, 0) + 1
                        exp = d in official
                        if got is None:
                            diff_list.append({"date": d.isoformat(),
                                              "official_open": bool(exp),
                                              "production_open": None,
                                              "production_source": src})
                        elif bool(got) != exp:
                            diff_list.append({"date": d.isoformat(),
                                              "official_open": bool(exp),
                                              "production_open": bool(got),
                                              "production_source": src})
                # v486: every HK 1990-2027 year must use the official history.
                # No exchange_calendars or benchmark-observation proxy is a
                # production source, even where its dates happen to match.
                production_source_ok = True
                if area == "hk" and comparable:
                    production_source_ok = (
                        set(source_counts) == {"hk_official_history"}
                        and source_counts.get("hk_official_history") == len(_year_days(y))
                    )
                evidence_complete = bool((manifest["years"][area][ys] or {}).get("evidence_complete"))
                policy_override = False
                if area == "hk" and y in HK_PENDING_HSI_REPAIR_YEARS:
                    status = PENDING_HSI_STATUS
                    policy_override = True
                elif area == "hk" and y in HK_PRODUCTION_UNAVAILABLE_YEARS:
                    status = PRODUCTION_UNAVAILABLE_STATUS
                    policy_override = True
                elif not production_source_ok:
                    status = PRODUCTION_SOURCE_MISMATCH_STATUS
                elif not evidence_complete:
                    status = EVIDENCE_PARTIAL_STATUS
                elif not comparable:
                    status = PRODUCTION_UNAVAILABLE_STATUS
                elif len(diff_list) == 0:
                    status = OFFICIAL_VERIFIED_STATUS
                else:
                    status = PRODUCTION_DIFFERS_STATUS
                area_out[str(y)] = {
                    "status": status,
                    "evidence_complete": evidence_complete,
                    "evidence_basis": (manifest["years"][area][ys] or {}).get(
                        "evidence_basis"
                    ),
                    "daily_open_days_verified": bool(
                        (manifest["years"][area][ys] or {}).get(
                            "daily_open_days_verified"
                        )
                    ),
                    "evidence_level": (manifest["years"][area][ys] or {}).get("evidence_level"),
                    "source_ids": list((manifest["years"][area][ys] or {}).get("source_ids") or []),
                    "official_open_days_count": len(official),
                    "production": {
                        "comparable": comparable,
                        "comparison_reason": reason,
                        "benchmark_observations_in_year": len(bm_dates),
                        "source_counts": source_counts,
                        "days_compared": len(_year_days(y)) if comparable else 0,
                        "diff_count": len(diff_list) if comparable else None,
                        "diffs": diff_list,
                        "production_source_ok": production_source_ok,
                    },
                    "policy_override": policy_override,
                }
            markets[area] = {"years": area_out}
    verified: dict[str, list[int]] = {}
    pending: dict[str, list[int]] = {}
    unavailable: dict[str, list[int]] = {}
    for area, data in markets.items():
        v, p, u = [], [], []
        for ys, rec in data["years"].items():
            status = rec["status"]
            if status == OFFICIAL_VERIFIED_STATUS:
                v.append(int(ys))
            elif status == PENDING_HSI_STATUS:
                p.append(int(ys))
            elif status == PRODUCTION_UNAVAILABLE_STATUS:
                u.append(int(ys))
        verified[area] = sorted(v)
        pending[area] = sorted(p)
        unavailable[area] = sorted(u)
    policy_years = policy.get("hk_pending_hsi_repair_years") or []
    policy_unavailable = policy.get("hk_production_unavailable_years") or []
    report = {
        "schema": REPORT_SCHEMA,
        "manifest_sha256": _canonical_sha256(manifest),
        "benchmarks_sha256": None,  # filled by caller that owns the file bytes
        "policy": {
            "hk_pending_hsi_repair_years": sorted(int(x) for x in policy_years),
            "hk_production_unavailable_years": sorted(int(x) for x in policy_unavailable),
        },
        "official_verified_years": {k: sorted(v) for k, v in verified.items()},
        "pending_hsi_repair_years": {k: sorted(v) for k, v in pending.items()},
        "production_unavailable_years": {k: sorted(v) for k, v in unavailable.items()},
        "official_verified_ranges": {k: _group_years(v) for k, v in verified.items()},
        "markets": markets,
        "totals": {
            "official_verified_market_years": sum(len(v) for v in verified.values()),
            "by_market": {k: len(v) for k, v in verified.items()},
        },
    }
    return report


# ---------------------------------------------------------------------------
# evidence audit / derivation
# ---------------------------------------------------------------------------
def _source_text_from_disk(source: Mapping[str, Any], evidence_dir: pathlib.Path) -> str:
    tf = source.get("text_file")
    if tf:
        p = _resolve_inside(evidence_dir, str(tf))
        return p.read_text(encoding="utf-8")
    raw_rel = str(source.get("raw_file") or "")
    raw = _resolve_inside(evidence_dir, raw_rel).read_bytes()
    if raw_rel.lower().endswith((".html", ".htm")):
        return normalize_html(raw)
    raise EvidenceError(f"source {source.get('id')} has no textual payload")


def _validate_date_list(values: Any, year: int, *, allow_weekends: bool = False) -> tuple[set[dt.date], list[str]]:
    errs: list[str] = []
    out: set[dt.date] = set()
    if not isinstance(values, list):
        return out, ["not a list"]
    prev: dt.date | None = None
    for raw in values:
        d = _as_date(raw)
        if d is None:
            errs.append(f"invalid date {raw!r}")
            continue
        if d.year != year:
            errs.append(f"date outside year: {raw!r}")
        if not allow_weekends and d.weekday() >= 5:
            errs.append(f"weekend date in weekday list: {raw!r}")
        if prev is not None and d <= prev:
            errs.append(f"dates not strictly increasing at {raw!r}")
        if d in out:
            errs.append(f"duplicate date {raw!r}")
        out.add(d)
        prev = d
    return out, errs


def _audit_sources(evidence_dir: pathlib.Path, manifest: Mapping[str, Any]
                   ) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    sources_in = manifest.get("sources")
    if not isinstance(sources_in, list):
        return {}, ["manifest sources must be a list"], warnings
    sources: dict[str, dict[str, Any]] = {}
    for i, s in enumerate(sources_in):
        if not isinstance(s, dict):
            errors.append(f"sources[{i}] not an object")
            continue
        sid = s.get("id")
        if not isinstance(sid, str) or not sid:
            errors.append(f"sources[{i}] missing id")
            continue
        if sid in sources:
            errors.append(f"duplicate source id: {sid}")
            continue
        sources[sid] = s
        if s.get("market") not in ("cn", "hk"):
            errors.append(f"{sid}: bad market")
        if s.get("evidence_level") not in ALLOWED_EVIDENCE_LEVELS:
            errors.append(f"{sid}: bad evidence_level {s.get('evidence_level')!r}")
        if not s.get("title"):
            errors.append(f"{sid}: missing title")
        if not s.get("publisher"):
            errors.append(f"{sid}: missing publisher")
        if not s.get("verified_at"):
            errors.append(f"{sid}: missing verified_at")
        if not s.get("source_url") and not s.get("source_document"):
            errors.append(f"{sid}: needs source_url or source_document")
        # raw bytes
        raw_rel = str(s.get("raw_file") or "")
        try:
            raw_path = _resolve_inside(evidence_dir, raw_rel)
            raw = raw_path.read_bytes()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{sid}: raw evidence unavailable ({raw_rel}): {exc}")
            raw = None
        if raw is not None:
            if len(raw) != s.get("raw_bytes"):
                errors.append(f"{sid}: raw byte count mismatch")
            if _sha256_bytes(raw) != s.get("raw_sha256"):
                errors.append(f"{sid}: raw sha256 mismatch")
        # text bytes
        if s.get("text_file"):
            try:
                text_path = _resolve_inside(evidence_dir, str(s["text_file"]))
                text_raw = text_path.read_bytes()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sid}: text evidence unavailable: {exc}")
                text_raw = None
            if text_raw is not None:
                if len(text_raw) != s.get("text_bytes"):
                    errors.append(f"{sid}: text byte count mismatch")
                if _sha256_bytes(text_raw) != s.get("text_sha256"):
                    errors.append(f"{sid}: text sha256 mismatch")
                if raw is not None and s.get("text_recompute") == "html_visible_text":
                    expected = normalize_html(raw).encode("utf-8")
                    if expected != text_raw:
                        errors.append(f"{sid}: text is not reproducible from raw HTML")
        elif s.get("kind") not in ("hk_calendar_page_html",):
            errors.append(f"{sid}: parsed PDF/HTML source has no text decode")
        # closure markers
        if s.get("fixed_closures") is not None:
            fd = s.get("fixed_closures")
            if not isinstance(fd, list) or not fd:
                errors.append(f"{sid}: fixed_closures must be a non-empty list")
            else:
                for raw_d in fd:
                    d = _as_date(raw_d)
                    if d is None or d.weekday() >= 5:
                        errors.append(f"{sid}: fixed closure is not a weekday: {raw_d!r}")
        if s.get("manual_closures") is not None:
            mc = s.get("manual_closures")
            if not isinstance(mc, list):
                errors.append(f"{sid}: manual_closures must be a list")
            else:
                for raw_d in mc:
                    d = _as_date(raw_d)
                    if d is None or d.weekday() >= 5:
                        errors.append(f"{sid}: manual closure is not a weekday: {raw_d!r}")
        markers = s.get("verification_markers") or []
        if markers:
            try:
                searchable = _source_text_from_disk(s, evidence_dir)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{sid}: cannot read text for marker check: {exc}")
            else:
                for marker in markers:
                    if not isinstance(marker, str) or marker not in searchable:
                        errors.append(f"{sid}: verification marker not found: {marker!r}")
    return sources, errors, warnings


def _audit_years(evidence_dir: pathlib.Path, manifest: Mapping[str, Any],
                 sources: Mapping[str, Mapping[str, Any]]
                 ) -> tuple[dict[str, dict[int, set[dt.date]]], dict[str, dict[int, set[dt.date]]], list[str], list[str]]:
    """Validate every year's evidence and re-derive actual open days."""
    errors: list[str] = []
    warnings: list[str] = []
    derived: dict[str, dict[int, set[dt.date]]] = {"cn": {}, "hk": {}}
    scheduled: dict[str, dict[int, set[dt.date]]] = {"cn": {}, "hk": {}}
    years_map = manifest.get("years")
    if not isinstance(years_map, dict):
        return derived, scheduled, ["manifest years must be an object"], warnings
    used: set[str] = set()
    for area in ("cn", "hk"):
        area_years = years_map.get(area)
        if not isinstance(area_years, dict) or not area_years:
            errors.append(f"missing years for {area}")
            continue
        for ys, rec in sorted(area_years.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0):
            if not str(ys).isdigit():
                errors.append(f"{area}: non-integer year {ys!r}")
                continue
            y = int(ys)
            if not isinstance(rec, dict):
                errors.append(f"{area} {y}: year record is not an object")
                continue
            prefix = f"{area} {y}"
            coverage_start = _as_date(rec.get("coverage_start"))
            coverage_end = _as_date(rec.get("coverage_end"))
            if coverage_start != dt.date(y, 1, 1) or coverage_end != dt.date(y, 12, 31):
                errors.append(f"{prefix}: yearly coverage must be 01-01..12-31")
            raw_scheduled, e1 = _validate_date_list(rec.get("scheduled_open_days"), y)
            raw_actual, e2 = _validate_date_list(rec.get("official_open_days"), y)
            temp_dates, e3 = _validate_date_list(rec.get("temporary_closures") or [], y)
            errors.extend(f"{prefix} scheduled: {x}" for x in e1)
            errors.extend(f"{prefix} actual: {x}" for x in e2)
            errors.extend(f"{prefix} temporary: {x}" for x in e3)
            if rec.get("evidence_level") not in ALLOWED_EVIDENCE_LEVELS:
                errors.append(f"{prefix}: bad year evidence_level")
            sids = rec.get("source_ids") or []
            if not isinstance(sids, list) or not sids:
                errors.append(f"{prefix}: no source_ids")
                sids = []
            if len(set(sids)) != len(sids):
                errors.append(f"{prefix}: duplicate source_ids")
            srcs: list[Mapping[str, Any]] = []
            for sid in sids:
                used.add(str(sid))
                s = sources.get(str(sid))
                if s is None:
                    errors.append(f"{prefix}: unknown source {sid!r}")
                else:
                    if s.get("market") != area:
                        errors.append(f"{prefix}: source {sid!r} belongs to another market")
                    srcs.append(s)
            derivation = rec.get("derivation")
            try:
                if area == "cn":
                    if derivation == "cn_yearbook_open_days":
                        computed_sched = set(raw_scheduled)
                        computed_actual = set(raw_scheduled) - temp_dates
                        if any(s.get("kind") != "cn_yearbook_pdf" for s in srcs):
                            errors.append(f"{prefix}: yearbook derivation needs only yearbook source")
                        if temp_dates:
                            # Official yearbook dates are actual days; closures are already excluded.
                            computed_actual = set(raw_actual)
                    elif derivation == "cn_notice_closures":
                        if not srcs:
                            raise EvidenceError("no sources")
                        annual_closed: set[dt.date] = set()
                        special_closed: set[dt.date] = set()
                        annual_count = 0
                        for s in srcs:
                            kind = s.get("kind")
                            if kind not in ("cn_annual_holiday_notice_html",
                                            "cn_special_holiday_notice_html"):
                                errors.append(f"{prefix}: non-notice source in notice derivation: {s.get('id')}")
                                continue
                            text = _source_text_from_disk(s, evidence_dir)
                            target_year = int(s.get("target_year") or y)
                            parsed = parse_cn_notice_closures(text, target_year)
                            in_year = {d for d in parsed if d.year == y and d.weekday() < 5}
                            if kind == "cn_annual_holiday_notice_html":
                                annual_count += 1
                                annual_closed |= in_year
                            else:
                                special_closed |= in_year
                                if s.get("manual_closures"):
                                    special_closed |= {d for d in (_as_date(x) for x in s["manual_closures"])
                                                       if d is not None and d.year == y and d.weekday() < 5}
                        if annual_count == 0:
                            errors.append(f"{prefix}: no annual holiday notice source")
                        computed_sched = _weekdays_in(y) - annual_closed
                        computed_temp = special_closed - annual_closed
                        computed_actual = computed_sched - computed_temp
                    else:
                        errors.append(f"{prefix}: unknown CN derivation {derivation!r}")
                        computed_sched = set(raw_scheduled)
                        computed_temp = set(temp_dates)
                        computed_actual = set(raw_actual)
                        computed_sched = computed_actual | computed_temp
                else:
                    if derivation == "hk_official_dates":
                        computed_target = set(raw_actual)
                        computed_temp = set(temp_dates)
                        computed_sched = computed_target | computed_temp
                        computed_actual = computed_target
                        for cs in srcs:
                            if cs.get("kind") in ("hk_full_day_closure_notice_html",
                                                  "hk_special_holiday_notice_pdf"):
                                for raw_d in cs.get("fixed_closures") or []:
                                    d = _as_date(raw_d)
                                    if d is not None and d.year == y and d not in computed_temp:
                                        errors.append(
                                            f"{prefix}: closure source {cs.get('id')} date {raw_d} "
                                            "is not in temporary_closures")
                    elif derivation == "hk_aoi_daily_dates":
                        aoi_sources = [
                            s for s in srcs
                            if s.get("kind") == "hk_aoi_daily_closing_html"
                        ]
                        if len(aoi_sources) != 1:
                            errors.append(
                                f"{prefix}: expected exactly one HKEX AOI daily source, "
                                f"got {len(aoi_sources)}"
                            )
                            computed_sched = set(raw_scheduled)
                            computed_temp = set(temp_dates)
                            computed_actual = set(raw_actual)
                        else:
                            aoi = aoi_sources[0]
                            raw = _resolve_inside(
                                evidence_dir, str(aoi["raw_file"])
                            ).read_bytes()
                            aoi_year_range = aoi.get("year_range")
                            try:
                                parsed = parse_hk_aoi_daily_dates(
                                    raw,
                                    year_range=tuple(aoi_year_range),
                                    corrections=aoi.get("date_corrections") or [],
                                )
                            except Exception as exc:  # noqa: BLE001
                                errors.append(
                                    f"{prefix}: AOI parse failed: "
                                    f"{type(exc).__name__}: {exc}"
                                )
                                computed_sched = set(raw_scheduled)
                                computed_temp = set(temp_dates)
                                computed_actual = set(raw_actual)
                            else:
                                computed_actual = set(parsed.get(y, []))
                                computed_temp = set(temp_dates)
                                computed_sched = computed_actual | computed_temp
                                # An annual-count publication is required for
                                # these AOI-derived years; the count must match
                                # both the daily rows and the stored published count.
                                annual_sources = [
                                    s for s in srcs
                                    if s.get("id") == "hk_factbook_2020"
                                ]
                                if len(annual_sources) != 1:
                                    errors.append(
                                        f"{prefix}: missing hk_factbook_2020 annual-count source"
                                    )
                                else:
                                    try:
                                        annual_counts = parse_hk_factbook_annual_counts(
                                            _source_text_from_disk(
                                                annual_sources[0], evidence_dir
                                            )
                                        )
                                    except Exception as exc:  # noqa: BLE001
                                        errors.append(
                                            f"{prefix}: Fact Book annual count parse failed: "
                                            f"{type(exc).__name__}: {exc}"
                                        )
                                    else:
                                        if y not in annual_counts:
                                            errors.append(
                                                f"{prefix}: Fact Book 2020 has no count for {y}"
                                            )
                                        else:
                                            if len(computed_actual) != annual_counts[y]:
                                                errors.append(
                                                    f"{prefix}: AOI-derived count "
                                                    f"{len(computed_actual)} != Fact Book count "
                                                    f"{annual_counts[y]}"
                                                )
                                            if (rec.get("published_trading_days") is not None
                                                    and rec.get("published_trading_days")
                                                    != annual_counts[y]):
                                                errors.append(
                                                    f"{prefix}: published_trading_days != "
                                                    "Fact Book 2020 annual count"
                                                )
                                for cs in srcs:
                                    if cs.get("kind") in (
                                        "hk_full_day_closure_notice_html",
                                        "hk_special_holiday_notice_pdf",
                                    ):
                                        for raw_d in cs.get("fixed_closures") or []:
                                            d = _as_date(raw_d)
                                            if (d is not None and d.year == y
                                                    and d not in computed_temp):
                                                errors.append(
                                                    f"{prefix}: closure source "
                                                    f"{cs.get('id')} date {raw_d} is not in "
                                                    "temporary_closures"
                                                )
                    elif derivation == "hk_factbook_daily_dates":
                        fact_books = [
                            s for s in srcs
                            if s.get("kind") == "hk_factbook_pdf"
                            and int(s.get("target_year") or 0) == y
                        ]
                        if len(fact_books) != 1:
                            errors.append(
                                f"{prefix}: expected exactly one Fact Book daily source, "
                                f"got {len(fact_books)}"
                            )
                            computed_sched = set(raw_scheduled)
                            computed_temp = set(temp_dates)
                            computed_actual = set(raw_actual)
                        else:
                            try:
                                dates = set(
                                    parse_hk_factbook_daily_dates(
                                        _source_text_from_disk(
                                            fact_books[0], evidence_dir
                                        ),
                                        y,
                                    )
                                )
                            except Exception as exc:  # noqa: BLE001
                                errors.append(
                                    f"{prefix}: Fact Book daily table parse failed: "
                                    f"{type(exc).__name__}: {exc}"
                                )
                                computed_sched = set(raw_scheduled)
                                computed_temp = set(temp_dates)
                                computed_actual = set(raw_actual)
                            else:
                                computed_actual = dates
                                computed_temp = set(temp_dates)
                                computed_sched = computed_actual | computed_temp
                                for cs in srcs:
                                    if cs.get("kind") in (
                                        "hk_full_day_closure_notice_html",
                                        "hk_special_holiday_notice_pdf",
                                    ):
                                        for raw_d in cs.get("fixed_closures") or []:
                                            d = _as_date(raw_d)
                                            if (d is not None and d.year == y
                                                    and d not in computed_temp):
                                                errors.append(
                                                    f"{prefix}: closure source "
                                                    f"{cs.get('id')} date {raw_d} is not in "
                                                    "temporary_closures"
                                                )
                    elif derivation == "hk_calendar_schedule":
                        calendars = [s for s in srcs if s.get("kind") in
                                     ("hk_legacy_calendar_pdf", "hk_holiday_schedule_pdf",
                                      "hk_calendar_page_html")]
                        if len(calendars) != 1:
                            errors.append(f"{prefix}: expected exactly one HKEX calendar source, got {len(calendars)}")
                            computed_sched = set(raw_scheduled)
                            computed_temp = set(temp_dates)
                            computed_actual = computed_sched - computed_temp
                        else:
                            cal = calendars[0]
                            kind = cal.get("kind")
                            if kind == "hk_calendar_page_html":
                                raw = _resolve_inside(evidence_dir, str(cal["raw_file"])).read_bytes()
                                holidays = {d for e in parse_hk_calendar_page_events(raw, y)
                                            for d in [_as_date(e["date"])] if d is not None and d.year == y}
                            else:
                                txt = _source_text_from_disk(cal, evidence_dir)
                                holidays = set(parse_hk_legacy_calendar_text(txt, y) if kind == "hk_legacy_calendar_pdf"
                                               else parse_hk_annual_schedule_text(txt, y))
                                holidays = {d for d in holidays if d.year == y}
                            computed_sched = _weekdays_in(y) - holidays
                            closure_sources = [s for s in srcs if s.get("kind") in
                                               ("hk_full_day_closure_notice_html", "hk_special_holiday_notice_pdf")]
                            computed_temp = set()
                            for cs in closure_sources:
                                for raw_d in cs.get("fixed_closures") or []:
                                    d = _as_date(raw_d)
                                    if d is not None and d.year == y:
                                        computed_temp.add(d)
                            computed_actual = computed_sched - computed_temp
                    else:
                        errors.append(f"{prefix}: unknown HK derivation {derivation!r}")
                        computed_sched = set(raw_scheduled)
                        computed_temp = set(temp_dates)
                        computed_actual = set(raw_actual)
                # compare derived values to stored values
                if computed_sched != raw_scheduled:
                    errors.append(f"{prefix}: scheduled_open_days mismatch with derivation")
                if computed_actual != raw_actual:
                    errors.append(f"{prefix}: official_open_days mismatch with derivation")
                if derivation in (
                    "cn_notice_closures",
                    "hk_calendar_schedule",
                    "hk_aoi_daily_dates",
                    "hk_factbook_daily_dates",
                ):
                    if computed_temp != temp_dates:
                        errors.append(f"{prefix}: temporary_closures mismatch with derivation")
                if raw_actual & temp_dates:
                    errors.append(f"{prefix}: temporary closure present in official_open_days")
                if raw_actual - raw_scheduled:
                    errors.append(f"{prefix}: official open day not in scheduled_open_days")
                if (raw_actual | temp_dates) != raw_scheduled:
                    errors.append(f"{prefix}: scheduled != actual union temporary closures")
                published = rec.get("published_trading_days")
                if published is not None and published != len(raw_actual):
                    errors.append(f"{prefix}: published_trading_days != actual open-day count")
                complete = rec.get("evidence_complete")
                gaps = rec.get("raw_gaps") or []
                if not isinstance(gaps, list):
                    errors.append(f"{prefix}: raw_gaps must be a list")
                if complete is True and gaps:
                    errors.append(f"{prefix}: evidence_complete=true with raw_gaps")
                if complete is False and not gaps:
                    errors.append(f"{prefix}: evidence_complete=false must name raw gaps")
                derived[area][y] = raw_actual
                scheduled[area][y] = raw_scheduled
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{prefix}: derivation failed: {type(exc).__name__}: {exc}")
    unused = sorted(set(sources) - used)
    if unused:
        warnings.append("unused evidence sources: " + ", ".join(unused))
    return derived, scheduled, errors, warnings


def _audit_evidence(evidence_dir: pathlib.Path,
                    manifest_path: pathlib.Path,
                    benchmarks_path: pathlib.Path
                    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, list[str], list[str]]:
    """Return manifest, benchmarks, and audit errors. No network, no writes."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        manifest = load_manifest(manifest_path)
    except Exception as exc:  # noqa: BLE001
        return {}, {}, None, [f"manifest load failed: {exc}"], warnings
    try:
        bench = load_benchmarks(benchmarks_path)
    except Exception as exc:  # noqa: BLE001
        return manifest, {}, None, [f"benchmark snapshot load failed: {exc}"], warnings
    policy = manifest.get("policy") or {}
    if sorted(policy.get("hk_pending_hsi_repair_years") or []) != sorted(HK_PENDING_HSI_REPAIR_YEARS):
        errors.append("policy hk_pending_hsi_repair_years does not match the mandated v486 empty set")
    if sorted(policy.get("hk_production_unavailable_years") or []) != sorted(HK_PRODUCTION_UNAVAILABLE_YEARS):
        errors.append("policy hk_production_unavailable_years does not match the mandated v486 empty set")
    coverage_meta = manifest.get("coverage")
    if not isinstance(coverage_meta, dict):
        errors.append("manifest coverage must be an object")
    else:
        for area in ("cn", "hk"):
            area_years = (manifest.get("years") or {}).get(area) or {}
            vals = sorted(int(y) for y in area_years if str(y).isdigit())
            spec = coverage_meta.get(area)
            if not vals:
                errors.append(f"manifest coverage {area}: no years")
                continue
            if vals != list(range(vals[0], vals[-1] + 1)):
                errors.append(f"manifest coverage {area}: non-contiguous years")
            if not isinstance(spec, dict):
                errors.append(f"manifest coverage {area}: missing metadata")
            else:
                try:
                    first, last = int(spec.get("first_year")), int(spec.get("last_year"))
                except (TypeError, ValueError):
                    errors.append(f"manifest coverage {area}: bad first_year/last_year")
                else:
                    if first != vals[0] or last != vals[-1]:
                        errors.append(f"manifest coverage {area}: metadata does not match year map")
    # benchmark file binding
    bf = manifest.get("benchmark") or {}
    if (bf.get("file") != benchmarks_path.name and bf.get("file") != BENCHMARK_NAME):
        errors.append("manifest benchmark file name mismatch")
    bp = pathlib.Path(benchmarks_path)
    try:
        bbytes = bp.read_bytes()
    except OSError as exc:
        errors.append(f"benchmark snapshot unavailable: {exc}")
        bbytes = b""
    else:
        if bf.get("sha256") and _sha256_bytes(bbytes) != bf.get("sha256"):
            errors.append("benchmark snapshot sha256 mismatch")
    if bench:
        src_path = bench.get("source_path")
        src_sha = bench.get("source_sha256")
        if not src_path or not src_sha:
            errors.append("benchmark snapshot must record source_path and source_sha256")
    sources, e1, w1 = _audit_sources(evidence_dir, manifest)
    errors.extend(e1)
    warnings.extend(w1)
    derived, _scheduled, e2, w2 = _audit_years(evidence_dir, manifest, sources) if sources else ({}, {}, [], [])
    errors.extend(e2)
    warnings.extend(w2)
    # enforce that any year claiming official_verified is evidence-complete.
    for area in ("cn", "hk"):
        for ys, rec in ((manifest.get("years") or {}).get(area) or {}).items():
            if isinstance(rec, dict) and rec.get("evidence_complete") is not True:
                if rec.get("official_verified_claimed"):
                    errors.append(f"{area} {ys}: official_verified_claimed without complete evidence")
    # v486: HK evidence must state its basis explicitly. Daily-record years
    # carry daily_open_days_verified=true; annual-schedule years must be
    # evidence_complete=true and must not claim to be daily actual records.
    for ys, rec in ((manifest.get("years") or {}).get("hk") or {}).items():
        if not isinstance(rec, dict):
            continue
        basis = rec.get("evidence_basis")
        if basis not in ("official_daily_record", "official_annual_schedule"):
            errors.append(f"hk {ys}: bad or missing evidence_basis {basis!r}")
        elif basis == "official_daily_record":
            if rec.get("daily_open_days_verified") is not True:
                errors.append(f"hk {ys}: daily-record year requires daily_open_days_verified=true")
        elif basis == "official_annual_schedule":
            if rec.get("daily_open_days_verified") is not False:
                errors.append(f"hk {ys}: annual-schedule year must keep daily_open_days_verified=false")
            if rec.get("evidence_complete") is not True:
                errors.append(f"hk {ys}: annual-schedule year requires evidence_complete=true")
    for area in ("cn", "hk"):
        for ys, rec in ((manifest.get("years") or {}).get(area) or {}).items():
            if not isinstance(rec, dict):
                continue
            if (rec.get("official_verified_claimed")
                    and rec.get("daily_open_days_verified") is False):
                errors.append(
                    f"{area} {ys}: official_verified_claimed without daily actual-record verification"
                )
    return manifest, bench, {"derived": derived, "sources": sources}, errors, warnings


def build_verification_report(*, evidence_dir: pathlib.Path | None = None,
                              manifest_path: pathlib.Path | None = None,
                              benchmarks_path: pathlib.Path | None = None) -> dict[str, Any]:
    """Rebuild the deterministic verification report from evidence + production.

    Raises ``EvidenceError`` when evidence integrity fails. Does not write.
    """
    root = pathlib.Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
    mp = pathlib.Path(manifest_path) if manifest_path is not None else root / MANIFEST_NAME
    bp = pathlib.Path(benchmarks_path) if benchmarks_path is not None else root / BENCHMARK_NAME
    manifest, bench, ctx, errors, warnings = _audit_evidence(root, mp, bp)
    if errors:
        raise EvidenceError("; ".join(errors))
    report = _compare_production(manifest, bench, ctx["derived"], root,
                                 manifest.get("policy") or {})
    try:
        report["benchmarks_sha256"] = _sha256_bytes(bp.read_bytes())
    except OSError:
        report["benchmarks_sha256"] = None
    report["warnings"] = list(warnings)
    return report


def verify_evidence(*, evidence_dir: pathlib.Path | None = None,
                    manifest_path: pathlib.Path | None = None,
                    benchmarks_path: pathlib.Path | None = None,
                    report_path: pathlib.Path | None = None,
                    check_report: bool = True) -> dict[str, Any]:
    """Offline fail-closed verification of the saved official-calendar bundle."""
    root = pathlib.Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
    mp = pathlib.Path(manifest_path) if manifest_path is not None else root / MANIFEST_NAME
    bp = pathlib.Path(benchmarks_path) if benchmarks_path is not None else root / BENCHMARK_NAME
    rp = pathlib.Path(report_path) if report_path is not None else root / REPORT_NAME
    manifest, bench, ctx, errors, warnings = _audit_evidence(root, mp, bp)
    if errors:
        return {"ok": False, "errors": errors, "warnings": warnings,
                "report": None, "official_verified_ranges": {}}
    try:
        recomputed = _compare_production(manifest, bench, ctx["derived"], root,
                                         manifest.get("policy") or {})
        recomputed["benchmarks_sha256"] = _sha256_bytes(bp.read_bytes())
        recomputed["warnings"] = list(warnings)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"comparison failed: {type(exc).__name__}: {exc}")
        return {"ok": False, "errors": errors, "warnings": warnings,
                "report": None, "official_verified_ranges": {}}
    if check_report:
        try:
            saved = _read_json(rp)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"saved verification report unavailable: {exc}")
        else:
            if saved != recomputed:
                errors.append("saved verification report does not match recomputed report")
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "report": recomputed,
        "official_verified_ranges": recomputed.get("official_verified_ranges") or {},
    }


def evidence_fingerprint(*, evidence_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """按证据目录全部文件内容计算内容指纹；任何文件增删改都改变指纹。"""
    root = pathlib.Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root).as_posix()
        if rel == EVIDENCE_REF_NAME:
            continue
        data = p.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        total_bytes += len(data)
        entries.append({"path": rel, "bytes": len(data), "sha256": digest})
        h.update(rel.encode("utf-8") + b"\0" + digest.encode("ascii") + b"\n")
    return {
        "algorithm": "iia-evidence-tree-sha256/1",
        "fingerprint": h.hexdigest(),
        "files": len(entries),
        "bytes": total_bytes,
        "entries": entries,
    }


def evidence_ref(*, evidence_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """生成报告/快照只写不复制证据包的内容引用。"""
    root = (pathlib.Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR).resolve()
    fp = evidence_fingerprint(evidence_dir=root)
    manifest_path = root / MANIFEST_NAME
    manifest_sha = (hashlib.sha256(manifest_path.read_bytes()).hexdigest()
                    if manifest_path.is_file() else None)
    return {
        "schema": "iia-official-evidence-ref/1",
        "path": str(root),
        "copied": False,
        "fingerprint_algorithm": fp["algorithm"],
        "fingerprint": fp["fingerprint"],
        "manifest_sha256": manifest_sha,
        "files": fp["files"],
        "bytes": fp["bytes"],
    }


def _evidence_cache_path(evidence_dir: pathlib.Path) -> pathlib.Path:
    repo_root = pathlib.Path(evidence_dir).resolve().parent.parent
    return repo_root / "cache" / "official_calendar_history_verified.json"


def _verification_inputs_fingerprint() -> str:
    """验证结论还依赖生产日历、比对代码和版本；任一变化都作废旧缓存。"""
    h = hashlib.sha256()
    names = ("VERSION", "market_calendar.json", "market_calendar_hk.json",
             "market_holidays.json", "valuation_window.py",
             "hk_official_calendar.py", "official_calendar_history.py")
    for name in names:
        p = BASE / name
        h.update(name.encode("utf-8") + b"\0")
        if p.is_file():
            h.update(hashlib.sha256(p.read_bytes()).digest())
        h.update(b"\n")
    override = os.environ.get("IIA_HK_OFFICIAL_CALENDAR")
    if override:
        h.update(b"env:IIA_HK_OFFICIAL_CALENDAR\0")
        try:
            h.update(hashlib.sha256(pathlib.Path(override).read_bytes()).digest())
        except OSError:
            h.update(b"missing")
        h.update(b"\n")
    return h.hexdigest()


def verify_evidence_cached(*, evidence_dir: pathlib.Path | None = None,
                           cache_path: pathlib.Path | None = None,
                           force: bool = False) -> dict[str, Any]:
    """同一证据内容指纹只完整验证一次；指纹变化或 force 时从头全量验证。"""
    root = (pathlib.Path(evidence_dir) if evidence_dir is not None
            else EVIDENCE_DIR).resolve()
    cp = pathlib.Path(cache_path) if cache_path is not None else _evidence_cache_path(root)
    fp = evidence_fingerprint(evidence_dir=root)
    inputs_fp = _verification_inputs_fingerprint()
    cache_key = hashlib.sha256(
        (fp["fingerprint"] + "|" + fp["algorithm"] + "|" + inputs_fp).encode("ascii")
    ).hexdigest()
    # 若验证函数被替换（测试注入/显式替代检查器），不得复用原验证器缓存。
    if verify_evidence is not _ORIGINAL_VERIFY_EVIDENCE:
        force = True
    if not force:
        try:
            cached = json.loads(cp.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cached = {}
        if (isinstance(cached, dict) and cached.get("schema") == EVIDENCE_CACHE_SCHEMA
                and cached.get("fingerprint") == fp["fingerprint"]
                and cached.get("algorithm") == fp["algorithm"]
                and cached.get("cache_key") == cache_key
                and cached.get("ok") is True):
            try:
                saved = json.loads((root / REPORT_NAME).read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "cached": True,
                        "errors": [f"cached evidence report unavailable: {exc}"],
                        "report": None, "official_verified_ranges": {},
                        "fingerprint": fp["fingerprint"]}
            saved_sha = hashlib.sha256(
                (root / REPORT_NAME).read_bytes()).hexdigest()
            if saved_sha != cached.get("report_sha256"):
                return {"ok": False, "cached": True,
                        "errors": ["verification report changed after cache"],
                        "report": None, "official_verified_ranges": {},
                        "fingerprint": fp["fingerprint"]}
            return {
                "ok": True, "cached": True, "errors": [], "warnings": [],
                "report": saved,
                "official_verified_ranges": saved.get("official_verified_ranges") or {},
                "fingerprint": fp["fingerprint"],
                "fingerprint_algorithm": fp["algorithm"],
                "cache_key": cache_key,
                "inputs_fingerprint": inputs_fp,
                "files": fp["files"], "bytes": fp["bytes"],
            }
    result = verify_evidence(evidence_dir=root)
    result = dict(result)
    result["cached"] = False
    result["fingerprint"] = fp["fingerprint"]
    result["fingerprint_algorithm"] = fp["algorithm"]
    result["cache_key"] = cache_key
    result["inputs_fingerprint"] = inputs_fp
    result["files"] = fp["files"]
    result["bytes"] = fp["bytes"]
    if result.get("ok") is True:
        rp = root / REPORT_NAME
        record = {
            "schema": EVIDENCE_CACHE_SCHEMA,
            "ok": True,
            "algorithm": fp["algorithm"],
            "fingerprint": fp["fingerprint"],
            "cache_key": cache_key,
            "inputs_fingerprint": inputs_fp,
            "files": fp["files"],
            "bytes": fp["bytes"],
            "report_sha256": (hashlib.sha256(rp.read_bytes()).hexdigest()
                              if rp.is_file() else None),
            "verified_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            tmp = cp.with_suffix(cp.suffix + ".tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True, indent=1)
                           + "\n", encoding="utf-8", newline="\n")
            tmp.replace(cp)
        except OSError:
            pass
    else:
        try:
            if cp.is_file():
                cp.unlink()
        except OSError:
            pass
    return result


_ORIGINAL_VERIFY_EVIDENCE = verify_evidence


def write_verification_report(*, evidence_dir: pathlib.Path | None = None,
                              manifest_path: pathlib.Path | None = None,
                              benchmarks_path: pathlib.Path | None = None,
                              report_path: pathlib.Path | None = None) -> dict[str, Any]:
    """Write a rebuilt report after audit succeeds; returns the written report."""
    root = pathlib.Path(evidence_dir) if evidence_dir is not None else EVIDENCE_DIR
    rp = pathlib.Path(report_path) if report_path is not None else root / REPORT_NAME
    report = build_verification_report(evidence_dir=root, manifest_path=manifest_path,
                                       benchmarks_path=benchmarks_path)
    rp.write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                  encoding="utf-8")
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _summary(result: Mapping[str, Any]) -> dict[str, Any]:
    rep = result.get("report") or {}
    return {
        "ok": bool(result.get("ok")),
        "errors": list(result.get("errors") or []),
        "warnings": list(result.get("warnings") or []),
        "official_verified_years": rep.get("official_verified_years"),
        "pending_hsi_repair_years": rep.get("pending_hsi_repair_years"),
        "production_unavailable_years": rep.get("production_unavailable_years"),
        "totals": rep.get("totals"),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", action="store_true", help="verify the saved bundle offline")
    parser.add_argument("--write-report", action="store_true", help="rebuild and write verification_report.json")
    parser.add_argument("--manifest", type=pathlib.Path, default=None)
    parser.add_argument("--benchmarks", type=pathlib.Path, default=None)
    parser.add_argument("--report", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)
    if args.write_report:
        try:
            write_verification_report(manifest_path=args.manifest,
                                      benchmarks_path=args.benchmarks,
                                      report_path=args.report)
        except Exception as exc:  # noqa: BLE001
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        return 0
    res = verify_evidence(manifest_path=args.manifest,
                          benchmarks_path=args.benchmarks,
                          report_path=args.report) if (args.manifest or args.benchmarks or args.report) \
        else verify_evidence()
    print(json.dumps(_summary(res), ensure_ascii=False, indent=1, sort_keys=True))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    raise SystemExit(main())
