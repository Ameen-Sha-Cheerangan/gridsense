import numpy as np
import pandas as pd

from app.model.ridge import fit, frame, predict, rolling_origin, wape


def synthetic(days=70, feeders=("F01", "F02")):
    rng = np.random.default_rng(1)
    idx = pd.date_range("2024-06-01", periods=days * 24, freq="h", tz="UTC")
    load = []
    for i, f in enumerate(feeders):
        base = 100 * (i + 1)
        daily = 1 + 0.3 * np.sin(2 * np.pi * (idx.hour + 5.5) / 24)
        weekly = np.where(idx.weekday >= 5, 0.85, 1.0)
        load.append(pd.DataFrame({"feeder_id": f, "ts_start": idx,
                                  "load_kw": base * daily * weekly + rng.normal(0, 3, len(idx))}))
    load = pd.concat(load)
    weather = pd.DataFrame({"zone": "Z1", "ts_start": idx, "temp_c": 28 + 4 * np.sin(2 * np.pi * idx.hour / 24)})
    feeders_df = pd.DataFrame({"feeder_id": list(feeders), "zone": "Z1"})
    return frame(load, weather, set(), feeders_df)


def test_frame_adds_24_future_hours_without_actuals():
    df = synthetic()
    fut = df[df["y"].isna()]
    assert len(fut) == 2 * 24 and fut["lag24"].notna().all()


def test_temperature_input_is_yesterdays():
    df = synthetic()
    row = df.iloc[100]
    same_hour_yesterday = df[(df.feeder_id == row.feeder_id) & (df.ts == row.ts - pd.Timedelta(hours=24))]
    assert row.temp_lag24 == 28 + 4 * np.sin(2 * np.pi * same_hour_yesterday.ts.dt.hour.iloc[0] / 24)


def test_ridge_beats_seasonal_naive_on_noisy_data():
    df = synthetic()
    m = rolling_origin(df, origins=2, days=7)["metrics"]
    assert m["ridge_wape"] < m["seasonal_naive_7d_wape"]


def test_predict_is_scaled_per_feeder():
    df = synthetic()
    model = fit(df[df["y"].notna()])
    fut = df[df["y"].isna()].copy()
    p = predict(fut, model)
    assert p[fut.feeder_id.to_numpy() == "F02"].mean() > 1.5 * p[fut.feeder_id.to_numpy() == "F01"].mean()


def test_wape():
    assert wape(np.array([10.0, 10.0]), np.array([9.0, 11.0])) == 0.1


def test_future_rows_follow_each_feeders_own_last_actual():
    """A feeder one hour behind still gets its full 24 hours (this once dropped to 23 and failed the sanity check)."""
    from app.model.ridge import future_rows
    df = synthetic()
    last_f02 = df[(df.feeder_id == "F02") & df.y.notna()].ts.max()
    behind = df[~((df.feeder_id == "F02") & (df.ts == last_f02))].copy()   # F02 loses its newest actual
    behind.loc[(behind.feeder_id == "F02") & (behind.ts > last_f02 - pd.Timedelta(hours=1)), "y"] = np.nan
    fut = future_rows(behind)
    assert (fut.groupby("feeder_id").size() >= 24).all()


def test_diwali_2024_is_a_holiday_on_ist_days():
    """A14: the Q4 2024 supplement reaches the holiday feature (the holidays table holds Python dates). Days are
    IST: 19:00 UTC on 30 October (00:30 IST on the 31st) is already Diwali, 18:00 UTC (23:30 IST) is not."""
    from datetime import date
    idx = pd.date_range("2024-10-29", periods=4 * 24, freq="h", tz="UTC")
    load = pd.DataFrame({"feeder_id": "F01", "ts_start": idx, "load_kw": 100.0})
    weather = pd.DataFrame({"zone": "Z1", "ts_start": idx, "temp_c": 25.0})
    df = frame(load, weather, {date(2024, 10, 31)}, pd.DataFrame({"feeder_id": ["F01"], "zone": "Z1"}))
    on = df.set_index("ts")["holiday"]
    assert on[pd.Timestamp("2024-10-30 19:00", tz="UTC")] == 1.0 and on[pd.Timestamp("2024-10-30 18:00", tz="UTC")] == 0.0
    assert on.sum() == 24
