# Decision record 0024: feeder_corr and temp_sensitivity features

**Squad / author:** Anomaly Intelligence (Siddhaarth)  
**Status:** proposed. Becomes accepted when a model trained with these features passes the gate (see Consequences).

## Context
Brief 8.2 lists two features the pipeline did not have: `feeder_corr` ("meters on one feeder should move together")
and `temp_sensitivity` ("cooling or heating load should respond to weather"). A meter that is bypassed, dead or
replaced by a fixed load stops following its feeder and the weather, which the existing features (level, night/day
ratio, zero share, trend, peer deviation, feeder gap) only catch indirectly.

The model reads daily aggregates (`SOURCES` in `app/model/pipeline.py`), not hourly series, and the offline snapshot
stores exactly those query results (decision record 0005).

## Options considered
1. **Hourly correlation and slope**, as written in the brief. Closest to the brief, but needs hourly readings in the
   snapshot (about 3.9 million readings, against one row per meter per day for the daily totals), which makes the
   snapshot and the training run much larger.
2. **Daily correlation and slope** over the same 60-day window, from daily totals. Needs one new feeder-level source
   (the feeder's zone) and one weather source (daily mean temperature per zone). The snapshot grows by one row per zone per day, which is small.
3. **Leave the features out** and say so in the evaluation. Rejected: both are named in the brief, and the first
   one is cheap.

## Decision
Option 2.
- `feeder_corr`: Pearson correlation between the meter's daily kWh and its feeder's daily kWh over the window.
- `temp_sensitivity`: slope of the meter's daily kWh on the zone's daily mean temperature, divided by the meter's
  mean daily kWh, so it reads as "share of use per degree C" and a large and a small consumer are comparable.
- Only complete days count (at least 20 hourly readings), and a meter needs at least 14 such days in the window.
  Below that, or when the temperature is flat, the value is missing and takes the category median, like every other
  feature (`features_at`).
- The window ends before the label date, as for the other features, so no reading after an inspection leaks in
  (`tests/test_new_features.py`).
- Reasons shown to the inspector: low `feeder_corr` ("follows its feeder's load much less than similar meters"), and
  low or high `temp_sensitivity`. A high `feeder_corr` is not suspicious and has no reason text.
- Scoring uses the feature list stored inside each model (`model["features"]`), so the model being served keeps
  working after this change. The new features only take effect once a model trained with them is imported and passes the gate.

## Consequences
- Daily totals hide hour-of-day behaviour: a meter that is bypassed only at night still correlates with its feeder
  on daily totals. `night_day_ratio` covers that case. Revisit with hourly data if the error analysis shows misses here.
- Temperature is one reading per zone, so every meter in a zone sees the same weather, and a meter with no
  cooling or heating load has a slope near 0 legitimately. That is why it is compared with category peers, not with zero.
- Both features are computed on synthetic data in which the weather and feeder relationships are simplified (data card).
  Results say how well the method works on that data, not on a real network.
- The snapshot now has six tables. An older four-table snapshot still builds: both features are then the category median.
- **Not measured yet.** After the offline retrain, add here: blend PR-AUC and precision@10 on the fixed holdout
  `anomaly-holdout-v1` with and without the two features, against the current champion and the peer-distance rule.
  With about 10 confirmed meters, one label moves precision@10 by 0.10, so quote the range. If the features do not
  help, say so and keep the champion.
