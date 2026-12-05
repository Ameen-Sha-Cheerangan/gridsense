# Decision record 0001: cleaning rules for the raw data

**Squad / author:** Platform  
**Status:** accepted

## Context
The raw exports disagree with the data contract (`contracts/conventions.md`) and with each other. Profiling found:

| Problem | Where | Size |
|---|---|---|
| Three timestamp styles (`+05:30`, `Z`, `DD/MM/YYYY HH:MM`) | meter readings, feeder load | every file |
| Timestamps with no zone | weather | all rows |
| Mixed units: Wh and kWh, MW and kW, °F and °C | readings, load, weather | ~5%, ~2%, ~4% of rows |
| Meter IDs in lower case or with a trailing space | readings | ~0.2% of rows |
| Readings logged at :15, :30 or :45 | readings | ~2,200 a month |
| Duplicate keys, sometimes with different values | all hourly files | 11,548 readings, 546 load, 180 weather |
| Blank, negative or impossible values | all hourly files | see the data quality report |

## Options considered
1. Drop every row that breaks a rule. Simple, but loses data silently and the brief forbids it.
2. Repair what can be repaired safely, quarantine the rest with a reason, and report counts on every run.
3. Leave the raw data alone and let each squad clean it. Five inconsistent cleanings, and no single truth.

## Decision
Option 2. The rules live in `services/platform/pipeline/rules.py`, with unit tests.

| Rule | Action | Reason |
|---|---|---|
| Zone-less timestamps | Read as IST | The day-first readings follow the same daily load shape as the `+05:30` rows (night low near 03:00 IST), and weather temperature peaks at 14:00, which only fits local time. The `Z` rows are shifted by 5.5 hours, as expected for UTC. |
| Storage | UTC instants | The contract. Because the sources run on IST hours, UTC values end in :30. |
| Off-the-hour readings | Moved to the start of their IST hour; an on-the-hour reading for the same hour wins | They fill hours that are otherwise missing, so quarantining them would create gaps. |
| Units | Convert Wh→kWh, MW→kW, °F→°C | Lossless. |
| Meter IDs | Trim, upper case | `m000219` matches a real meter in `meters.csv`. |
| Duplicates | Keep the row that appears latest in the export | The brief's rule. The removed count is reported. |
| Blank value | Quarantine (`missing_value`) | The hour becomes a gap and is then treated by the gap rule. |
| Negative energy or load | Quarantine | Physically impossible for consumption. |
| Meter kWh in one hour above 3 × sanctioned kW | Quarantine | In the loaded data the 99.9th percentile of kWh ÷ sanctioned kW is 0.77; the rejected values are isolated spikes, many 10 to 100 times normal. |
| Feeder load above 2.5 × rated kW | Quarantine | In the loaded data the 99.9th percentile of load ÷ rated kW is 0.71; the rejected values are spikes up to 3,374 kW on a 194 kW feeder. |
| Temperature outside −10 to 50 °C, humidity outside 0 to 100% | Quarantine | 30 readings between 53 and 74 °C in a coastal climate. |
| Gaps of 1 to 2 hours | Linear interpolation, `is_estimated = true` | The brief's rule. |
| Longer gaps | Left as missing rows, logged | A gap is not a zero. |
| Source flag `E` | Kept, `is_estimated = true` | The Anomaly squad decides whether to use estimated hours. |

## Consequences
- Downstream squads must convert to IST for hour-of-day features. This is stated in the data quality report.
- The `weather` table has no `is_estimated` column in the contract, so the 1,257 interpolated weather hours cannot be flagged per row. They are counted in the report. Adding the column would be an additive contract change if a squad needs it.
- The thresholds (3 ×, 2.5 ×) are judgement calls checked against the distribution, not physical limits. They are deliberately loose: a few kept values still reach 2.3 × rated (feeders) and 3.0 × sanctioned (meters), so smaller spikes pass through. The Forecast and Anomaly squads should use robust statistics or clip at their own percentile. A per-series rule (for example more than 5 × the series' rolling median) would catch more and is the next improvement. Revisit them if the review data (October to December) shows legitimate loads above them.
- Some quarantined meter spikes may be real anomalies (for example tampering). The Anomaly squad can read `quarantine_rows` if it wants them as a signal.
