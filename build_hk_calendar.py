# -*- coding: utf-8 -*-
"""Build the production HK official calendar from the frozen evidence bundle.

The production calendar is derived only from the independently verified
``official_open_days`` in ``official_evidence/calendar_history``.  This script
does not fetch data or repair evidence; it refuses to write if the evidence
audit fails or if the HK coverage is not the complete 1990-2027 range.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import sys

import official_calendar_history as och

BASE = pathlib.Path(__file__).resolve().parent
DEFAULT_PATH = BASE / "market_calendar_hk.json"
FIRST_YEAR = 1990
LAST_YEAR = 2027


def build_calendar() -> dict:
    manifest, _bench, ctx, errors, warnings = och._audit_evidence(
        och.EVIDENCE_DIR,
        och.default_manifest_path(),
        och.default_benchmark_path(),
    )
    if errors:
        raise RuntimeError("evidence audit failed: " + "; ".join(errors))
    hk_years = (manifest.get("years") or {}).get("hk") or {}
    if sorted(int(y) for y in hk_years) != list(range(FIRST_YEAR, LAST_YEAR + 1)):
        raise RuntimeError(
            f"HK evidence years must be {FIRST_YEAR}-{LAST_YEAR}, "
            f"got {sorted(hk_years, key=int)}"
        )
    derived = ctx["derived"]["hk"]
    open_dates: set[dt.date] = set()
    for y in range(FIRST_YEAR, LAST_YEAR + 1):
        open_dates.update(derived.get(y) or set())
    start = dt.date(FIRST_YEAR, 1, 1)
    end = dt.date(LAST_YEAR, 12, 31)
    sessions: list[dict] = []
    cursor = start
    while cursor <= end:
        is_open = cursor in open_dates
        sessions.append({
            "date": cursor.isoformat(),
            "is_open": is_open,
            "session_type": "full" if is_open else "closed",
        })
        cursor += dt.timedelta(days=1)
    if len(sessions) != (end - start).days + 1:
        raise RuntimeError("session coverage is not contiguous daily")
    if any(s["is_open"] and dt.date.fromisoformat(s["date"]).weekday() >= 5
           for s in sessions):
        raise RuntimeError("weekend open date in production calendar")

    verified = sorted(
        int(y) for y, rec in hk_years.items()
        if (rec or {}).get("evidence_complete") is True
    )
    partial = sorted(
        int(y) for y, rec in hk_years.items()
        if (rec or {}).get("evidence_complete") is not True
    )
    daily_verified = sorted(
        int(y) for y, rec in hk_years.items()
        if (rec or {}).get("daily_open_days_verified") is True
    )
    expected_daily = sorted(list(range(1990, 2012)) + [2014])
    if daily_verified != expected_daily:
        raise RuntimeError(
            "HK daily-record years must be 1990-2011 and 2014, "
            f"got {daily_verified}"
        )
    if any(
        (rec or {}).get("evidence_basis") == "official_daily_record"
        and (rec or {}).get("evidence_complete") is True
        for rec in hk_years.values()
    ):
        raise RuntimeError("daily-record year cannot be marked formal-calendar complete")

    # Build a descriptive source list from all HK evidence records.  Some old
    # sources have no live URL, so their official title/document is used.
    source_urls: list[str] = []
    seen: set[str] = set()
    for s in manifest.get("sources") or []:
        if s.get("market") != "hk":
            continue
        label = str(s.get("source_url") or s.get("source_document") or s.get("title") or "").strip()
        if label and label not in seen:
            seen.add(label)
            source_urls.append(label)

    return {
        "schema": "iia-official-hk-calendar/1",
        "calendar": "HKEX",
        "market": "hk",
        "coverage_start": start.isoformat(),
        "coverage_end": end.isoformat(),
        "description": (
            "香港交易所/政府官方历史开市日历证据生成的港股 1990–2027 生产开市日历（v486）。"
            "1990–2011、2014 的实际交易日有官方日度记录可核对，但正式年历/假期公告原件不完整"
            "（evidence_partial；daily_open_days_verified）；2012–2013、2015–2027 正式年历"
            "原件完整（official_verified；official_annual_schedule）。"
            "2028 年起未纳入。"
        ),
        "source": "HKEX/Government official historical calendar evidence; production HK calendar v486",
        "source_evidence": "official_evidence/calendar_history",
        "evidence_manifest_canonical_sha256": och._canonical_sha256(manifest),
        "official_verified_years": verified,
        "evidence_partial_years": partial,
        "daily_open_days_verified_years": daily_verified,
        "source_urls": source_urls,
        "generated_at": str(manifest.get("prepared_at") or dt.date.today().isoformat()),
        "sessions": sessions,
    }


def main(argv: list[str] | None = None) -> int:
    try:
        import config
        config.ensure_utf8_stdio()
    except Exception:  # noqa: BLE001
        pass
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=pathlib.Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    try:
        obj = build_calendar()
        args.out.write_text(
            json.dumps(obj, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    opens = sum(1 for s in obj["sessions"] if s["is_open"])
    print(
        f"wrote {args.out}: {len(obj['sessions'])} sessions, {opens} open days, "
        f"{obj['coverage_start']}..{obj['coverage_end']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
