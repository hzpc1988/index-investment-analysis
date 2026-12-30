# Official historical market-calendar evidence

This directory is the frozen, hash-pinned evidence bundle used by
`official_calendar_history.py`. It is independent of the production calendar
selection in `valuation_window.py`. Since v486, HK production uses the
official historical calendar for 1990-2027 as its only open-day source; the
`exchange_calendars` snapshot is a reference check only for 2020-2027. 2028+
is intentionally uncovered and must fail closed (no HSI or third-party
fallback).

## Scope and status

| Market / years | Evidence basis | Formal-calendar completeness | Production comparison |
| --- | --- | --- | --- |
| A-share 1998-2027 (30) | Official annual notices / yearbook daily tables | Complete (`official_verified`) | 0 differences |
| Hong Kong 1990-2011, 2014 (23) | Official daily records: HKEX AOI 1990-2004; official Fact Book daily HSI table 2005-2011, 2014 | Raw formal-calendar gaps remain (`evidence_partial`; `evidence_complete=false`) | 0 differences, source `hk_official_history` |
| Hong Kong 2012-2013, 2015-2027 (15) | Official annual calendars/schedules plus closure notices | Complete (`official_verified`; `evidence_basis=official_annual_schedule`) | 0 differences, source `hk_official_history` |

**The two evidence dimensions are deliberately separate:**

- `evidence_basis=official_daily_record` and `daily_open_days_verified=true`
  mean the actual open dates come from official daily records (AOI or the Fact
  Book daily index-closing table). For the 23 HK years above, the formal annual
  calendar raw attachments are still incomplete, so `evidence_complete=false`
  and the status remains `evidence_partial`.
- `evidence_basis=official_annual_schedule`, `evidence_complete=true` and
  `daily_open_days_verified=false` mean a complete official annual calendar /
  schedule was stored and independently parsed. These 15 HK years are
  `official_verified`.

There are **45 formally verified market-years** (A-share 30 + Hong Kong 15).
All HK 1990-2027 years are production-comparable using `hk_official_history`.
No HK year is `pending_hsi_repair` or `production_unavailable`.

## HK evidence and pinned corrections

- **1990-2004:** official HKEX AOI daily-closing archive HTML (three pages:
  1990-1994, 1995-1999, 2000-2004). The archive contains five visibly
  misprinted date labels, corrected only through the explicit `date_corrections`
  table: 1994-01-09→1994-09-09; 1985/03/27→1995-03-27;
  1987/06/28→1995-03-28; 1985/03/29→1995-03-29; the second 1997-11-17→1997-11-27.
- **1995 corroboration:** the April 1995 *Hong Kong Monthly Digest of Statistics*
  (Census and Statistics Department, p.99) lists 1995-03-27/28/29 with AOI values
  4181.69, 4232.31 and 4211.45, matching the three misdated AOI rows. Fact Book
  2020's annual counts corroborate 1990-1999.
- **1998 correction:** the AOI archive shows 1998-10-05 open and 1998-10-06
  closed; the prior reconstructed list had those two dates reversed and was
  corrected to 1998-10-05 open / 1998-10-06 closed.
- **2005-2011, 2014:** official Fact Book daily HSI closing tables (31 days x
  12 months), parsed independently. These are used as audit-side daily actual
  records only; HSI is never registered as a production open-day source.
- **2012-2013, 2015-2027:** official annual calendars, holiday schedules and
  full-day closure notices. 2020-2027 official schedules match the
  `exchange_calendars` snapshot on every day; production still uses official
  history only.
- **2028+:** not included in this bundle.

The bundle contains **79 official sources** (46 HK, 33 CN): 162,394,061 raw
bytes and 51,721,850 extracted-text bytes. All raw/text hashes are pinned.

## Files and commands

- `manifest.json`: schema `iia-official-calendar-history/2`; source hashes,
  year records, `evidence_basis`, `daily_open_days_verified`, policy and
  benchmark pin.
- `verification_report.json`: schema `iia-official-calendar-history-report/2`;
  per-year statuses, evidence basis, production diffs and totals.
- `benchmarks.json`: frozen 000001 / HSI comparison snapshot. It is an audit
  reference only, not official evidence. HSI is not registered as an HK
  production input.
- Repository-root `market_calendar_hk.json`: production 1990-2027 daily
  open/closed sessions generated from the independently re-derived HK actual
  open-day sets. It records `official_verified_years`,
  `evidence_partial_years` and `daily_open_days_verified_years` separately.
- `raw/` and `text/`: raw official HTML/PDF bytes and deterministic extracted
  text, keyed by market and source id.

Run from the repository root (offline; no network access is used):

```powershell
python official_calendar_history.py --verify
python official_calendar_history.py --write-report
python build_hk_calendar.py
python -m pytest stats/test_official_calendar_history.py -q
```

`--write-report` rebuilds `verification_report.json` only after the evidence
audit succeeds. `--verify` re-checks raw/text hashes, benchmark pin and the
current production comparison; it should exit 0 and print `ok: true`.
`build_hk_calendar.py` regenerates `market_calendar_hk.json` and refuses to
write if evidence verification or coverage invariants fail.

## Verification rules (fail-closed)

1. Manifest schema, source metadata, hashes, text reproducibility for AOI HTML,
   verification markers, continuous year coverage and benchmark file binding.
2. A-share derivations from yearbook tables or annual/special notices.
3. HK AOI years: exactly one AOI source, explicit correction table consumed
   exactly once with matching printed values, strict weekday ordering, year-range
   checks, and Fact Book 2020 annual counts matching both the AOI rows and the
   stored `published_trading_days`.
4. HK Fact Book daily years: exactly one matching Fact Book source; 31 x 12
   daily closing table parsed; temporary closures applied; stored actual and
   scheduled sets must match.
5. HK calendar/schedule years: annual calendar or holiday schedule plus closure
   notices recomputed from stored raw/text.
6. Every HK year must carry `evidence_basis`; daily-record years require
   `daily_open_days_verified=true`, annual-schedule years require
   `evidence_complete=true` and `daily_open_days_verified=false`.
7. Every HK 1990-2027 production day must resolve to
   `hk_official_history`; no pending or unavailable HK year is allowed. 2028+
   is uncovered and must not fall back to `exchange_calendars` or HSI.
8. Tampered hashes, unsupported policy changes, missing dates, wrong evidence
   status or a stale saved report return `ok: false` or raise `EvidenceError`.
