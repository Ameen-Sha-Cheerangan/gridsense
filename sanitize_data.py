from pathlib import Path
import time
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

CLEAN_HOURLY_PATH = OUT_DIR / "readings_clean_hourly.csv"
FEATURES_FALLBACK_PATH = OUT_DIR / "readings_anomaly_features.csv"
METERS_PATH = DATA_DIR / "meters.csv"
FEEDERS_PATH = DATA_DIR / "feeders.csv"
FEEDER_LOAD_PATH = DATA_DIR / "feeder_load_raw.csv"
WEATHER_PATH = DATA_DIR / "weather_raw.csv"
OUT_PATH = OUT_DIR / "readings_sanitized.csv"

MIN_TEMP_C = 0.0
MAX_TEMP_C = 50.0
MIN_HUMIDITY = 0.0
MAX_HUMIDITY = 100.0
START_2024 = pd.Timestamp("2024-01-01 00:00:00+05:30")
END_2024 = pd.Timestamp("2024-10-01 00:00:00+05:30")


def to_ist_hour(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata").dt.floor("h")


def main() -> None:
    t0 = time.perf_counter()
    if CLEAN_HOURLY_PATH.exists():
        src_path = CLEAN_HOURLY_PATH
    elif FEATURES_FALLBACK_PATH.exists():
        src_path = FEATURES_FALLBACK_PATH
    else:
        raise FileNotFoundError(
            f"Missing clean source file. Expected {CLEAN_HOURLY_PATH} or {FEATURES_FALLBACK_PATH}."
        )

    print(f"Starting cleanly from {src_path}...", flush=True)
    df = pd.read_csv(src_path)
    initial_rows = len(df)
    print(f"Initial rows: {initial_rows:,}", flush=True)

    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()
    df["ts_hour"] = pd.to_datetime(df["ts_hour"], errors="coerce")
    if df["ts_hour"].isna().any():
        bad_ts = int(df["ts_hour"].isna().sum())
        raise ValueError(f"Found {bad_ts} unparseable ts_hour values in {src_path}")
    if df["ts_hour"].dt.tz is None:
        df["ts_hour"] = df["ts_hour"].dt.tz_localize("Asia/Kolkata")
    else:
        df["ts_hour"] = df["ts_hour"].dt.tz_convert("Asia/Kolkata")
    df["ts_hour"] = df["ts_hour"].dt.floor("h")

    if "feeder_id" not in df.columns and METERS_PATH.exists():
        meters = pd.read_csv(METERS_PATH)
        meters["meter_id"] = meters["meter_id"].astype("string").str.strip().str.upper()
        if "feeder_id" in meters.columns:
            meters["feeder_id"] = meters["feeder_id"].astype("string").str.strip().str.upper()
        m_cols = [c for c in ["meter_id", "feeder_id", "category", "sanctioned_kw", "locality"] if c in meters.columns]
        df = df.merge(meters[m_cols].drop_duplicates("meter_id"), on="meter_id", how="left")

    if "zone" not in df.columns and "feeder_id" in df.columns and FEEDERS_PATH.exists():
        feeders = pd.read_csv(FEEDERS_PATH)
        feeders["feeder_id"] = feeders["feeder_id"].astype("string").str.strip().str.upper()
        if "zone" in feeders.columns:
            feeders["zone"] = feeders["zone"].astype("string").str.strip().str.upper()
        f_cols = [c for c in ["feeder_id", "zone", "zone_name", "rated_kw", "area_type"] if c in feeders.columns]
        df = df.merge(feeders[f_cols].drop_duplicates("feeder_id"), on="feeder_id", how="left")

    if "feeder_load_kw" not in df.columns and "feeder_id" in df.columns and FEEDER_LOAD_PATH.exists():
        fl = pd.read_csv(FEEDER_LOAD_PATH)
        fl["feeder_id"] = fl["feeder_id"].astype("string").str.strip().str.upper()
        fl["ts_hour"] = to_ist_hour(fl["timestamp"])
        fl = fl.dropna(subset=["ts_hour"])
        fl = fl[(fl["ts_hour"] >= START_2024) & (fl["ts_hour"] < END_2024)]
        if not fl.empty and "load_kw" in fl.columns:
            fl_hr = (
                fl.groupby(["feeder_id", "ts_hour"], as_index=False)["load_kw"]
                .mean()
                .rename(columns={"load_kw": "feeder_load_kw"})
            )
            df = df.merge(fl_hr, on=["feeder_id", "ts_hour"], how="left")

    missing_wx = [c for c in ["temp", "humidity_pct"] if c not in df.columns]
    if missing_wx and "zone" in df.columns and WEATHER_PATH.exists():
        wx = pd.read_csv(WEATHER_PATH)
        wx["zone"] = wx["zone"].astype("string").str.strip().str.upper()
        wx["ts_hour"] = to_ist_hour(wx["timestamp"])
        wx = wx.dropna(subset=["ts_hour"])
        wx = wx[(wx["ts_hour"] >= START_2024) & (wx["ts_hour"] < END_2024)]
        agg_map = {c: "mean" for c in missing_wx if c in wx.columns}
        if agg_map:
            wx_hr = wx.groupby(["zone", "ts_hour"], as_index=False).agg(agg_map)
            df = df.merge(wx_hr, on=["zone", "ts_hour"], how="left")

    num_cols = df.select_dtypes(include=[np.number]).columns
    inf_count = int(np.isinf(df[num_cols].to_numpy()).sum())
    df[num_cols] = df[num_cols].replace([np.inf, -np.inf], np.nan)
    print(f"Replaced {inf_count:,} infinite numeric entries with NaN.", flush=True)

    invalid_row_mask = pd.Series(False, index=df.index)

    if "value_kwh" in df.columns:
        df["value_kwh"] = pd.to_numeric(df["value_kwh"], errors="coerce")
        neg_kwh = df["value_kwh"] < 0
        df["is_negative_kwh"] = neg_kwh.fillna(False).astype("int8")
        print(f"Rows with value_kwh < 0 (kept & flagged): {int(neg_kwh.sum()):,}", flush=True)

    if "raw_row_count" in df.columns:
        neg_raw = df["raw_row_count"] < 0
        print(f"Rows with raw_row_count < 0: {int(neg_raw.sum()):,}", flush=True)
        invalid_row_mask |= neg_raw.fillna(False)

    if {"estimated_row_count", "raw_row_count"}.issubset(df.columns):
        bad_est = df["estimated_row_count"] > df["raw_row_count"]
        print(f"Rows with estimated_row_count > raw_row_count: {int(bad_est.sum()):,}", flush=True)
        invalid_row_mask |= bad_est.fillna(False)

    df = df[~invalid_row_mask].copy()
    print(f"Dropped {int(invalid_row_mask.sum()):,} infeasible reading rows -> {len(df):,} rows remaining.", flush=True)
    
    if "feeder_load_kw" in df.columns:
        neg_fl = df["feeder_load_kw"] < 0
        print(f"Feeder load values < 0 set to NaN: {int(neg_fl.sum()):,}", flush=True)
        df.loc[neg_fl.fillna(False), "feeder_load_kw"] = np.nan

    if "temp" in df.columns:
        bad_temp = (df["temp"] < MIN_TEMP_C) | (df["temp"] > MAX_TEMP_C)
        print(f"Temperature values outside [{MIN_TEMP_C}, {MAX_TEMP_C}] C set to NaN: {int(bad_temp.sum()):,}", flush=True)
        df.loc[bad_temp.fillna(False), "temp"] = np.nan

    if "humidity_pct" in df.columns:
        bad_hum = (df["humidity_pct"] < MIN_HUMIDITY) | (df["humidity_pct"] > MAX_HUMIDITY)
        print(f"Humidity values outside [{MIN_HUMIDITY}, {MAX_HUMIDITY}]% set to NaN: {int(bad_hum.sum()):,}", flush=True)
        df.loc[bad_hum.fillna(False), "humidity_pct"] = np.nan

    df.to_csv(OUT_PATH, index=False)
    print(f"\nSaved sanitized dataset in {time.perf_counter() - t0:.1f}s -> {OUT_PATH}", flush=True)
    print(f"Final shape: {df.shape[0]:,} rows x {df.shape[1]} columns", flush=True)


if __name__ == "__main__":
    main()
    