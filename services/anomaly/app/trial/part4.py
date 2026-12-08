from pathlib import Path
import time
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "outputs"
SANITIZED_PATH = OUT_DIR / "readings_sanitized.csv"
CLEAN_FALLBACK_PATH = OUT_DIR / "readings_clean_hourly.csv"
OUT_PATH = OUT_DIR / "readings_anomaly_features.csv"

Z_FLAG_THRESH = 3.0


def parse_ist_series(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata")


def main() -> None:
    t0 = time.perf_counter()
    src_path = SANITIZED_PATH if SANITIZED_PATH.exists() else CLEAN_FALLBACK_PATH
    if not src_path.exists():
        raise FileNotFoundError(
            f"Missing input file. Expected {SANITIZED_PATH} or {CLEAN_FALLBACK_PATH}."
        )

    print(f"Loading sanitized/source data from {src_path}...", flush=True)
    df = pd.read_csv(src_path)
    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()

    df["ts_hour"] = parse_ist_series(df["ts_hour"])
    if df["ts_hour"].isna().any():
        bad_count = int(df["ts_hour"].isna().sum())
        raise ValueError(f"Found {bad_count} unparseable ts_hour values in {src_path}")

    df = df.sort_values(["meter_id", "ts_hour"]).reset_index(drop=True)

    if "value_kwh" in df.columns:
        df["value_kwh"] = pd.to_numeric(df["value_kwh"], errors="coerce")
        df["value_kwh"] = df["value_kwh"].replace([np.inf, -np.inf], np.nan)
        if "is_negative_kwh" not in df.columns:
            df["is_negative_kwh"] = (df["value_kwh"] < 0).fillna(False).astype("int8")
        else:
            df["is_negative_kwh"] = (
                df["is_negative_kwh"]
                .fillna((df["value_kwh"] < 0).fillna(False))
                .astype("int8")
            )

    df["hour_of_day"] = df["ts_hour"].dt.hour.astype("int8")
    df["day_of_week"] = df["ts_hour"].dt.day_of_week.astype("int8")
    df["is_weekend"] = df["day_of_week"].isin([5, 6]).astype("int8")

    df["is_zero_kwh"] = (df["value_kwh"] == 0).astype("int8")
    if {"estimated_row_count", "raw_row_count"}.issubset(df.columns):
        df["est_ratio"] = np.where(
            df["raw_row_count"] > 0,
            df["estimated_row_count"] / df["raw_row_count"],
            0.0,
        )
    elif "est_ratio" not in df.columns:
        df["est_ratio"] = 0.0

    g_meter = df.groupby("meter_id", sort=False)["value_kwh"]
    df["diff_prev_1h"] = g_meter.diff().fillna(0.0)
    df["rolling_24h_mean_kwh"] = (
        g_meter.rolling(window=24, min_periods=1).mean().reset_index(level=0, drop=True)
    )
    df["rolling_24h_std_kwh"] = (
        g_meter.rolling(window=24, min_periods=2).std().reset_index(level=0, drop=True)
    )

    safe_rolling_std = df["rolling_24h_std_kwh"].replace(0, np.nan)
    df["rolling_24h_z_score"] = (
        (df["value_kwh"] - df["rolling_24h_mean_kwh"]) / safe_rolling_std
    ).fillna(0.0)

    meter_stats = (
        df.groupby("meter_id")["value_kwh"]
        .agg(["mean", "std"])
        .rename(columns={"mean": "meter_mean_kwh", "std": "meter_std_kwh"})
    )
    for col in ["meter_mean_kwh", "meter_std_kwh", "z_score_meter"]:
        if col in df.columns:
            df = df.drop(columns=[col])
    df = df.merge(meter_stats, on="meter_id", how="left")

    safe_std = df["meter_std_kwh"].replace(0, np.nan)
    df["z_score_meter"] = (
        (df["value_kwh"] - df["meter_mean_kwh"]) / safe_std
    ).fillna(0.0)

    hod_stats = (
        df.groupby(["meter_id", "hour_of_day"])["value_kwh"]
        .median()
        .rename("hod_median_kwh")
        .reset_index()
    )
    for col in ["hod_median_kwh", "hod_ratio"]:
        if col in df.columns:
            df = df.drop(columns=[col])
    df = df.merge(hod_stats, on=["meter_id", "hour_of_day"], how="left")
    df["hod_ratio"] = np.where(
        df["hod_median_kwh"] > 0,
        df["value_kwh"] / df["hod_median_kwh"],
        np.where(df["value_kwh"] > 0, np.nan, 1.0),
    )

    df["flag_high_z"] = (df["z_score_meter"].abs() >= Z_FLAG_THRESH).astype("int8")
    df["flag_high_rolling_z"] = (df["rolling_24h_z_score"].abs() >= Z_FLAG_THRESH).astype("int8")

    num_cols = df.select_dtypes(include=[np.number]).columns
    df[num_cols] = df[num_cols].replace([np.inf, -np.inf], np.nan)

    df.to_csv(OUT_PATH, index=False)
    print(f"Saved {OUT_PATH} in {time.perf_counter() - t0:.1f}s", flush=True)
    print(f"Shape: {df.shape[0]:,} rows x {df.shape[1]} columns", flush=True)
    print(f"Flagged negative kWh: {int(df['is_negative_kwh'].sum()):,}", flush=True)
    print(f"Flagged |z_score_meter| >= {Z_FLAG_THRESH}: {int(df['flag_high_z'].sum()):,}", flush=True)
    print(f"Flagged |rolling_24h_z_score| >= {Z_FLAG_THRESH}: {int(df['flag_high_rolling_z'].sum()):,}", flush=True)


if __name__ == "__main__":
    main()