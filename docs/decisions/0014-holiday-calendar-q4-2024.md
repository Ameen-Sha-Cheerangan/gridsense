# Decision record 0014: holiday calendar for October to December 2024

**Squad / author:** Platform (data pipeline)  
**Status:** accepted

## Context
`data/raw/holidays.csv` lists illustrative holidays from January 2023 to 7 September 2024. The forecast's `holiday`
input (`services/forecast/app/model/ridge.py`) reads the `holidays` table, which the pipeline loads from that file.
The review feeds October to December 2024 through the running system. Without holidays for those months, every day
of the review period, Diwali included, is an ordinary working day to the model. The raw files are read only
(`data/README.md`).

## Options considered
1. **Edit `data/raw/holidays.csv`.** Rejected: raw files stay untouched, and the raw zone is seeded from them.
2. **Upload a corrected `holidays.csv` to the raw zone.** Possible (`pipeline.raw_store`), but the change would
   live only in one storage account and would not be reviewed with the code.
3. **A documented supplement shipped with the pipeline**: `services/platform/pipeline/supplements/holidays_2024q4.csv`,
   added to the raw calendar at load time. **Chosen.** It is in version control, the pipeline records its checksum in
   each run's manifest (as `supplements/holidays_2024q4.csv`), and the raw file stays as delivered.

## Decision
- The pipeline's `holidays()` loads the raw calendar, then the supplement. A date in both keeps the raw row.
- The supplement holds five days, the same kinds as the 2023 rows of the raw file (national days and the Karnataka
  festivals the file already uses):

| Date | Name |
|---|---|
| 2024-10-02 | Gandhi Jayanti |
| 2024-10-12 | Dussehra |
| 2024-10-31 | Diwali |
| 2024-11-01 | Rajyotsava |
| 2024-12-25 | Christmas |

- **Source and status:** written by the team from the general 2024 public-holiday calendar for India and
  Karnataka, not checked against an official gazette notification. **The dates are illustrative**, like the raw
  file: every row's `note` says "supplement Q4 2024 - illustrative calendar - verify dates before relying on them".
  Some calendars put Diwali on 1 November, or give two days; the file follows the raw file's pattern of one day.
- The forecast service needs no change: it reads the `holidays` table, and its days are IST days (tested:
  `services/forecast/tests/test_ridge.py`, Diwali 2024 starts at 18:30 UTC on 30 October).

## Consequences
- After the next `docker compose run --rm pipeline`, the `holidays` table has 24 rows, and forecasts for the review
  period mark Diwali 2024 as a holiday.
- The ridge model has seen only the holidays of 2023 and 2024 so far. One holiday coefficient covers all of them,
  so Diwali is not modelled on its own. Better holiday effects need more years of data.
- The data quality report says the calendar is illustrative and lists this under "Issues not resolved and what we
  may have missed".
- Revisit if the programme supplies an official calendar or the review data comes with one: then that file
  replaces the supplement.
