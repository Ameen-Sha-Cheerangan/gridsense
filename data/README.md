# Data supplied by the programme

All data here is synthetic, created for training. It is **raw**: it behaves like real utility exports, which means it is not tidy.
Treat it as read only. The Platform squad's pipeline validates, cleans and loads it; the other squads work from the cleaned tables.

## Files (all under `data/raw/`)
| File | What it is | Main columns |
|---|---|---|
| `feeders.csv` | The 12 feeders and the areas they serve | feeder_id, zone, zone_name, rated_kw, areas, n_meters, area_type |
| `meters.csv` | Meter master data | meter_id, feeder_id, category, sanctioned_kw, install_date, locality |
| `meter_readings/meter_readings_raw_YYYY-MM.csv.gz` | Hourly meter readings, one file per month, January to September 2024 | meter_id, reading_ts, value, unit, quality |
| `feeder_load_raw.csv.gz` | Hourly feeder load, January 2023 to September 2024 | feeder_id, timestamp, load_kw, unit |
| `weather_raw.csv.gz` | Hourly weather per zone, January 2023 to September 2024 | zone, timestamp, temp, humidity_pct, unit |
| `holidays.csv` | Illustrative holiday calendar, January 2023 to September 2024 (October to December 2024: a documented supplement in `services/platform/pipeline/supplements/`, decision record 0014) | date, name, note |
| `outage_events.csv` | Recorded feeder outages | event_id, feeder_id, start_ts, end_ts, cause, planned |
| `inspections.csv` | Outcomes of past meter inspections (partial) | inspection_id, meter_id, inspected_on, outcome, inspector |
| `complaints.csv` | Customer complaints in free text | complaint_id, received_ts, channel, consumer_ref, area_text, text |
| `complaints_labelled_examples.csv` | 40 complaints with a category, feeder and hazard flag, as examples | complaint_id, category, feeder_id, hazard |
| `crews.csv` | Crew roster snapshot | crew_id, zone, skill, status, base |
| `documents/*.pdf` | Fictional operating procedures and standards for the Knowledge squad | n/a |

## Scale
Roughly 600 meters on 12 feeders, about 3.9 million meter readings, and about 180 thousand feeder-load rows.

## What to expect
- The data is imperfect on purpose. Check units, timestamp formats and time zones, gaps, duplicates, impossible values and identifier formats before trusting anything. Do not assume two files agree with each other.
- Timestamps in `outage_events.csv`, `inspections.csv` and `complaints.csv` are in local time (IST).
- `inspections.csv` is a small, non-random sample. It is not a full list of which meters are abnormal.
- No file tells you which meters are abnormal.

## What is held back
The last three months of 2024 are not included. They are used at the review: your running system is given that period and judged on it. Do not try to guess it. Build something that works on data it has not seen.

## Documents
The PDFs in `documents/` are fictional. Several have versions, and one is superseded. Real public regulations and manuals may be added by your trainer or by the Knowledge squad, after checking that they may be used.
