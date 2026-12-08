from pathlib import Path
import time
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

FEAT_PATH = OUT_DIR / "readings_anomaly_features.csv"
METERS_PATH = DATA_DIR / "meters.csv"
FEEDERS_PATH = DATA_DIR / "feeders.csv"
FEEDER_LOAD_PATH = DATA_DIR / "feeder_load_raw.csv"
WEATHER_PATH = DATA_DIR / "weather_raw.csv"
OUT_PATH = OUT_DIR / "readings_anomaly_classified.csv"

LOW_Z_THRESH = -3.0
HIGH_Z_THRESH = 3.0
ZONE_LOW_SHARE_THRESH = 0.80  # >= 80% of active zone meters dropping together
MIN_ZONE_METERS = 3
START_2024 = pd.Timestamp("2024-01-01 00:00:00+05:30")
END_2024 = pd.Timestamp("2024-10-01 00:00:00+05:30")


def to_ist_hour(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    ist = parsed.dt.tz_convert("Asia/Kolkata")
    return ist.dt.floor("h")


def merge_missing_columns(
    df: pd.DataFrame,
    right: pd.DataFrame,
    on: list[str],
    cols_to_add: list[str],
) -> pd.DataFrame:
    missing_cols = [c for c in cols_to_add if c not in df.columns and c in right.columns]
    if not missing_cols:
        return df
    return df.merge(right[on + missing_cols], on=on, how="left")


def main() -> None:
    t0 = time.perf_counter()
    if not FEAT_PATH.exists():
        raise FileNotFoundError(f"Missing feature file: {FEAT_PATH}")

    print(f"Loading {FEAT_PATH}...", flush=True)
    df = pd.read_csv(FEAT_PATH)
    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()
    df["ts_hour"] = to_ist_hour(df["ts_hour"])
    if df["ts_hour"].isna().any():
        bad_ts = int(df["ts_hour"].isna().sum())
        raise ValueError(f"Found {bad_ts} unparseable ts_hour values in {FEAT_PATH}")

    if "value_kwh" in df.columns:
        df["value_kwh"] = pd.to_numeric(df["value_kwh"], errors="coerce").replace([np.inf, -np.inf], np.nan)
        if "is_negative_kwh" not in df.columns:
            df["is_negative_kwh"] = (df["value_kwh"] < 0).fillna(False).astype("int8")
        else:
            df["is_negative_kwh"] = (
                df["is_negative_kwh"]
                .fillna((df["value_kwh"] < 0).fillna(False))
                .astype("int8")
            )
    elif "is_negative_kwh" not in df.columns:
        df["is_negative_kwh"] = np.int8(0)

    if METERS_PATH.exists():
        meters = pd.read_csv(METERS_PATH)
        meters["meter_id"] = meters["meter_id"].astype("string").str.strip().str.upper()
        if "feeder_id" in meters.columns:
            meters["feeder_id"] = meters["feeder_id"].astype("string").str.strip().str.upper()
        m_cols = [c for c in ["feeder_id", "category", "sanctioned_kw", "locality"] if c in meters.columns]
        df = merge_missing_columns(
            df,
            meters.drop_duplicates("meter_id"),
            on=["meter_id"],
            cols_to_add=m_cols,
        )

    if FEEDERS_PATH.exists() and "feeder_id" in df.columns:
        feeders = pd.read_csv(FEEDERS_PATH)
        feeders["feeder_id"] = feeders["feeder_id"].astype("string").str.strip().str.upper()
        if "zone" in feeders.columns:
            feeders["zone"] = feeders["zone"].astype("string").str.strip().str.upper()
        f_cols = [c for c in ["zone", "zone_name", "rated_kw", "area_type"] if c in feeders.columns]
        df = merge_missing_columns(
            df,
            feeders.drop_duplicates("feeder_id"),
            on=["feeder_id"],
            cols_to_add=f_cols,
        )

    if FEEDER_LOAD_PATH.exists() and "feeder_id" in df.columns:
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
            feeder_med = fl_hr.groupby("feeder_id")["feeder_load_kw"].median().rename("feeder_med_load_kw")
            fl_hr = fl_hr.merge(feeder_med, on="feeder_id", how="left")
            fl_hr["feeder_load_ratio"] = np.where(
                fl_hr["feeder_med_load_kw"] > 0,
                fl_hr["feeder_load_kw"] / fl_hr["feeder_med_load_kw"],
                1.0,
            )
            df = merge_missing_columns(
                df,
                fl_hr,
                on=["feeder_id", "ts_hour"],
                cols_to_add=["feeder_load_kw", "feeder_load_ratio"],
            )

    if WEATHER_PATH.exists() and "zone" in df.columns:
        wx = pd.read_csv(WEATHER_PATH)
        wx["zone"] = wx["zone"].astype("string").str.strip().str.upper()
        wx["ts_hour"] = to_ist_hour(wx["timestamp"])
        wx = wx.dropna(subset=["ts_hour"])
        wx = wx[(wx["ts_hour"] >= START_2024) & (wx["ts_hour"] < END_2024)]
        if not wx.empty:
            agg_map = {c: "mean" for c in ["temp", "humidity_pct"] if c in wx.columns}
            if agg_map:
                wx_hr = wx.groupby(["zone", "ts_hour"], as_index=False).agg(agg_map)
                if "temp" in wx_hr.columns:
                    z_med = wx_hr.groupby("zone")["temp"].median().rename("zone_med_temp")
                    wx_hr = wx_hr.merge(z_med, on="zone", how="left")
                    wx_hr["temp_diff_from_med"] = wx_hr["temp"] - wx_hr["zone_med_temp"]
                df = merge_missing_columns(
                    df,
                    wx_hr,
                    on=["zone", "ts_hour"],
                    cols_to_add=["temp", "humidity_pct", "temp_diff_from_med"],
                )

    low_z_mask = (df["z_score_meter"] <= LOW_Z_THRESH) | (df["rolling_24h_z_score"] <= LOW_Z_THRESH)
    high_z_mask = (df["z_score_meter"] >= HIGH_Z_THRESH) | (df["rolling_24h_z_score"] >= HIGH_Z_THRESH)
    neg_kwh_mask = df["is_negative_kwh"] == 1
    is_anom = low_z_mask | high_z_mask | neg_kwh_mask

    if "feeder_id" in df.columns:
        df["_feeder_low_cnt"] = low_z_mask.groupby([df["feeder_id"], df["ts_hour"]], dropna=False).transform("sum")
    else:
        df["_feeder_low_cnt"] = 0

    if "zone" in df.columns:
        zone_grp = df.groupby(["zone", "ts_hour"], dropna=False)
        df["_zone_low_cnt"] = low_z_mask.groupby([df["zone"], df["ts_hour"]], dropna=False).transform("sum")
        df["_zone_total_cnt"] = zone_grp["meter_id"].transform("count")
        df["_zone_low_share"] = np.where(
            df["_zone_total_cnt"] > 0,
            df["_zone_low_cnt"] / df["_zone_total_cnt"],
            0.0,
        )
        zone_wide_drop = (
            (df["_zone_total_cnt"] >= MIN_ZONE_METERS)
            & (df["_zone_low_share"] >= ZONE_LOW_SHARE_THRESH)
        )
    else:
        zone_wide_drop = pd.Series(False, index=df.index)

    feeder_load_ratio = df["feeder_load_ratio"].fillna(1.0) if "feeder_load_ratio" in df.columns else pd.Series(1.0, index=df.index)
    outage_context = (
        zone_wide_drop
        | (df["_feeder_low_cnt"] >= 3)
        | (feeder_load_ratio <= 0.4)
    )
    warm_day = (
        df["temp_diff_from_med"].fillna(0.0) >= 3.0
        if "temp_diff_from_med" in df.columns
        else pd.Series(False, index=df.index)
    )

    conditions = [
        ~is_anom,
        neg_kwh_mask,
        is_anom & (df["est_ratio"] >= 0.5),
        low_z_mask & outage_context,
        low_z_mask & ~outage_context,
        high_z_mask & warm_day,
        high_z_mask & ~warm_day,
    ]
    choices = [
        "normal",
        "negative_or_reverse_kwh",
        "estimation_heavy_anomaly",
        "possible_power_outage",
        "possible_tampering_or_meter_drop",
        "weather_related_spike",
        "unexplained_high_spike",
    ]

    df["anomaly_reason"] = np.select(conditions, choices, default="other_anomaly")
    df = df.drop(
        columns=[
            c
            for c in ["_feeder_low_cnt", "_zone_low_cnt", "_zone_total_cnt", "_zone_low_share"]
            if c in df.columns
        ]
    )

    df.to_csv(OUT_PATH, index=False)
    print(f"Done in {time.perf_counter() - t0:.1f}s -> {OUT_PATH}", flush=True)
    print("\nAnomaly reason breakdown (excluding normal):")
    non_norm = df[df["anomaly_reason"] != "normal"]["anomaly_reason"].value_counts()
    print(non_norm.to_string())


if __name__ == "__main__":
    main()