# Official historical market-calendar evidence

This directory is the frozen, hash-pinned evidence bundle used by
`official_calendar_history.py`. It is independent of the production calendar
selection in `valuation_window.py`; v483 completed the HSI production repair:
production reads the official-derived HK historical calendar (repository-root
`market_calendar_hk.json`, generated from this bundle's official open-day sets
for 2001-2019). The raw/text evidence remains read-only; v483 updated the policy
and notes in `manifest.json` and rebuilt `verification_report.json`. `reports_distribution/20261227/distribution_oracle_inputs.json.gz`
is used only as a frozen *comparison* input (see `benchmarks.json`), not as
official calendar evidence.

## Scope and status

| Market / years | Evidence coverage | Status | Production `market_open` difference |
| --- | --- | --- | --- |
| A-share 1998-2027 (30 market-years) | Complete | `official_verified` | 0 in every year |
| Hong Kong 2012-2013, 2015-2027 (15 market-years) | Complete | `official_verified` | 0 in every year (2012-2019 production uses the official historical HK calendar after v483; 2020-2027 exchange_calendars already matched) |
| Hong Kong 2001-2011, 2014 (12 market-years) | Derived from official publications / calendars (recorded raw gaps; 2014 partial) | `evidence_partial` | 0 in every year after the v483 production repair (production uses the official-derived HK calendar; evidence remains incomplete, so not promoted to `official_verified`) |
| Hong Kong 1997-2000 | Partial / reconstructed evidence | `production_unavailable` | Not comparable: HSI observations are absent or insufficient in production |

**Total `official_verified`: 45 market-years.** v483 completes the HSI production
repair: Hong Kong 2001-2019 production uses the official-derived HK calendar
(`market_calendar_hk.json`), and no year is `pending_hsi_repair`. The policy in
`manifest.json` keeps Hong Kong 1997-2000 as production unavailable and requires
the pending set to be empty; 2001-2011 and 2014 are honestly reported as
`evidence_partial` (recorded raw gaps) even though production now matches the
official derived days with zero differences. Deleting or weakening these policy
checks fails verification.

### Corrections pinned by this bundle

- Hong Kong 2011: 2011-09-29 was a full-day typhoon market closure. The HKEX
  Fact Book 2011 reports **246** actual trading days for 2011 (p.17 and p.540);
  the fact book's schedule count before the one-off closure is 247. The
  normalized data treats 247 as scheduled days and removes 2011-09-29, giving
  246 actual open days. Before v483 production marked 2011-09-29 open and the
  five 2011 differences included that date; after the v483 production repair it
  is closed as official evidence requires.
- Hong Kong 2013: 2013-08-14 was a full-day typhoon closure, leaving **244**
  actual open days.
- Hong Kong 2015: 2015-09-03 was a one-off special public holiday and full-day
  closure; production is closed on that date. The pre-v483 three 2015
  differences were other dates, not 2015-09-03, and are eliminated by the v483
  production repair.
- Half-day or intraday-interrupted sessions remain open days under the
  "any session exists" convention: 2012-07-24, 2014-01-30, 2014-09-16,
  2014-12-24, 2014-12-31 and 2019-07-31 are present in the official day sets.
- A-share one-off closures are included exactly: 2015-09-03/04,
  2019-05-02/03, the 2020-01-31 Spring Festival extension (trading resumed
  2020-02-03), and 2018-12-31 (covered by the 2019 annual notice as well as
  the 2018 notice).

## Source inventory

The bundle contains **74** raw official sources: **139,062,335 raw bytes** and
**50,743,406 extracted text bytes**.

PDF-derived text files (37 files) contained PDF control bytes (form feed, NUL,
STX). Those control bytes are normalized to single ASCII spaces (byte length
unchanged) so the repository secret scanner can read the text; raw PDF bytes
and their SHA-256 are untouched, and only the text SHA-256 values in
`manifest.json` were refreshed.

### A-share 1998-2027

- 1998-2003, 2005-2009 and 2011 (12 years): official Shenzhen Stock Exchange
  (SZSE) *Market Statistics Yearbook* PDFs (`official_publication`). Trading
  days are independently derived from the "深证综合指数每日收市表" daily closing
  table (the word/coordinate table includes 31 day rows x 12 months).
- 2004, 2010 and 2012-2027: official Shanghai Stock Exchange annual holiday
  notices (`official_website_original`), with the annual closure lists parsed
  and Monday-Friday weekdays outside the listed closures counted as open days.
  2004 is the Shenzhen Municipal Government portal's official repost of the
  SZSE/SSE notices (`official_website_original`; publisher says it is a
  government portal repost).
- Additional official notices: 2015-09-03/04 (Victory Day),
  2019-05-02/03 (Labour Day adjustment), 2020-01-31 (Spring Festival
  extension). Years 2015, 2018, 2019 and 2020 are `multi_source_official`;
  other notice-derived years are `official_website_original`.
- The SZSE main site (`www.szse.cn`) was unreachable during collection; the
  yearbook PDFs were fetched from SZSE's official static document host
  (`docs.static.szse.cn`) and their hashes are pinned in `manifest.json`.
- A-share evidence has no raw gaps (`evidence_complete: true` for all 30
  years) and **zero** production differences in every year.

### Hong Kong 1997-2027

- 1999-2011 and 2014: official HKEX Fact Book PDFs (`official_publication`);
  1997 and 1998 planned/open dates are corroborated by the Fact Book 2009
  annual count, with legal-notice/gazette gaps recorded (`evidence_complete:
  false`). 1997-2000 are production unavailable, so no production claim is
  made for them.
- 2012, 2013, 2015, 2016 and 2017: official HKEX trading-calendar PDFs
  (`official_website_original` / `multi_source_official`), with public
  holidays derived from the calendar documents and full-day closures applied
  from official notices.
- 2019: official HKEX Calendar page HTML events (17 public holidays derived
  from the stored page).
- 2018 and 2020-2027: official HKEX annual holiday-schedule PDFs.
- Full-day closure notices stored as raw HTML: 2011-09-29, 2013-08-14,
  2016-08-02, 2016-10-21, 2017-08-23, 2020-10-13, 2021-10-13, 2023-07-17,
  2023-09-01, 2023-09-08 and 2024-09-06. The 2015-09-03 special holiday notice
  is stored as an official PDF. Each closure notice carries the date and a
  marker verified against its extracted text.
- Hong Kong evidence is `evidence_complete: true` for 2012-2027 except 2014;
  1997-2011 and 2014 have explicit `raw_gaps`. Recorded gaps include:
  - 1997/1998: legal notices / gazette PDFs were not stored; Fact Book 2009's
    annual count corroborates the count.
  - 1999-2009: standalone official general-holiday schedules/gazettes were not
    stored; some full-day weather closure notices (for example 1999-09-16,
    2001-07-06, 2001-07-25, 2008-08-06 and 2008-08-22) are not separately
    stored. Each year's stored Fact Book count corroborates the count.
  - 2010/2011/2014: a standalone annual holiday schedule/gazette was not
    stored. 2011 has a stored official no-trading notice and Fact Book count;
    2014 has the stored Fact Book raw PDF and count. After v483 production uses
    the official-derived calendar for these years and matches with zero
    differences, but the raw evidence remains incomplete, so they are reported
    as `evidence_partial`, not `official_verified`.
- Some older HKEX PDFs (`hk_factbook_1999` through `hk_factbook_2011`,
  `hk_calendar_2012`) have no live `source_url` recorded; their
  `source_document` field identifies the official publication, and raw files
  plus SHA-256 hashes are stored locally. All source records have a publisher,
  title, document reference and retrieval/verification metadata.

## Verification rules (fail-closed)

`verify_evidence()` runs offline and checks, among other things:

1. Manifest schema, required source metadata, policy year sets, continuous
   yearly coverage, and benchmark file hash / source pin.
2. Every raw source's byte count and SHA-256; every extracted text file's byte
   count and SHA-256; HTML visible text is recomputed from raw HTML and must
   match; closure markers must occur in the stored text.
3. A-share derivations are recomputed from yearbook tables or annual/special
   notice text; Hong Kong calendar/schedule derivations are recomputed from
   the official calendars, schedules or 2019 page events. Scheduled days must
   equal actual days union temporary closures; no temporary closure may remain
   an "open" day; listed closure dates must be supported by closure sources.
4. The production comparison is rebuilt against current
   `valuation_window.market_open` (which uses `market_calendar_hk.json` for HK
   2001-2019 after v483) and the frozen benchmark snapshot for any remaining
   proxy-covered years; every comparable year must match official evidence on
   every day (diff 0). The saved `verification_report.json` must exactly match
   the recomputed report and successful `official_verified` claims require
   complete evidence; evidence-partial years are allowed only for HK
   2001-2011/2014 and never count as verified. Production source is part of the
   claim: HK 2001-2019 must use `hk_official_history` for every compared day
   and HK 2020-2027 must use `exchange_calendars`/official calendar; a
   benchmark-observation proxy matching by coincidence is reported as
   `production_source_mismatch`, never `official_verified`.
5. Any mismatch, missing raw/text file, unsupported policy change or tampered
   saved report returns `ok: false` or raises `EvidenceError`. The independent
   `report_audit.audit_official_calendar_history()` additionally hard-requires
   HK 2001-2011/2014 to stay `evidence_partial`, HK 1997-2000 to stay
   `production_unavailable`, and the production sources above, so changing only
   metadata cannot promote a year to `official_verified`.

## Files and commands

- `manifest.json`: schema `iia-official-calendar-history/1`; source hashes,
  yearly derived day sets, policy and benchmark pin.
- `benchmarks.json`: schema `iia-calendar-history-production-benchmarks/1`;
  frozen 000001 (A-share) and HSI (Hong Kong) date snapshots from
  `reports_distribution/20261227/distribution_oracle_inputs.json.gz`. This is
  a comparison proxy, **not** official evidence.
- `verification_report.json`: schema
  `iia-official-calendar-history-report/1`; per-year statuses, evidence levels,
  production diffs and the 45-market-year verified totals.
- Repository-root `market_calendar_hk.json` (not inside this evidence bundle):
  production HK daily open/closed sessions 2001-2019 generated from this
  bundle's official open-day sets; audited against the evidence on every run.
- `raw/` and `text/`: raw official HTML/PDF bytes and deterministic extracted
  text, keyed by market and source id.

Run from the repository root (offline; no network access is used):

```powershell
python official_calendar_history.py --verify
python official_calendar_history.py --write-report
python -m pytest stats/test_official_calendar_history.py -q
```

`--write-report` rebuilds `verification_report.json` only after the evidence
audit succeeds. `--verify` then re-chains the saved report, raw/text hashes,
benchmark snapshot and current production comparison; it should exit 0 and
print `ok: true`. Tests copy small JSON files into a temporary directory and
tamper with them (source hash, a derived day, policy, saved report status) to
prove the verifier fails closed.
