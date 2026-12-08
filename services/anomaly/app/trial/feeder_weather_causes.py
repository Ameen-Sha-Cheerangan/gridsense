from pathlib import Path
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

CLASSIFIED_PATH = OUT_DIR / "readings_anomaly_classified.csv"
FEEDER_LOAD_PATH = DATA_DIR / "feeder_load_raw.csv"
WEATHER_PATH = DATA_DIR / "weather_raw.csv"

START_2024 = pd.Timestamp("2024-01-01 00:00:00+05:30")
END_2024 = pd.Timestamp("2024-10-01 00:00:00+05:30")


def to_ist_hour(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata").dt.floor("h")


def main() -> None:
    if not CLASSIFIED_PATH.exists():
        raise FileNotFoundError(f"Classified file not found: {CLASSIFIED_PATH}")

    df = pd.read_csv(CLASSIFIED_PATH)
    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()
    if "feeder_id" in df.columns:
        df["feeder_id"] = df["feeder_id"].astype("string").str.strip().str.upper()
    if "zone" in df.columns:
        df["zone"] = df["zone"].astype("string").str.strip().str.upper()

    df["ts_hour"] = to_ist_hour(df["ts_hour"])
    if df["ts_hour"].isna().any():
        bad_ts = int(df["ts_hour"].isna().sum())
        raise ValueError(f"Found {bad_ts} unparseable ts_hour values in {CLASSIFIED_PATH}")

    if "feeder_load_kw" not in df.columns and FEEDER_LOAD_PATH.exists() and "feeder_id" in df.columns:
        fl = pd.read_csv(FEEDER_LOAD_PATH)
        fl["feeder_id"] = fl["feeder_id"].astype("string").str.strip().str.upper()
        fl["ts_hour"] = to_ist_hour(fl["timestamp"])
        fl = fl.dropna(subset=["ts_hour"])
        fl = fl[(fl["ts_hour"] >= START_2024) & (fl["ts_hour"] < END_2024)]
        if "load_kw" in fl.columns:
            fl["load_kw"] = pd.to_numeric(fl["load_kw"], errors="coerce")
            fl.loc[fl["load_kw"] < 0, "load_kw"] = np.nan
            fl_hr = (
                fl.groupby(["feeder_id", "ts_hour"], as_index=False)["load_kw"]
                .mean()
                .rename(columns={"load_kw": "feeder_load_kw"})
            )
            df = df.merge(fl_hr, on=["feeder_id", "ts_hour"], how="left")

    missing_wx = [c for c in ["temp", "humidity_pct"] if c not in df.columns]
    if missing_wx and WEATHER_PATH.exists() and "zone" in df.columns:
        wx = pd.read_csv(WEATHER_PATH)
        wx["zone"] = wx["zone"].astype("string").str.strip().str.upper()
        wx["ts_hour"] = to_ist_hour(wx["timestamp"])
        wx = wx.dropna(subset=["ts_hour"])
        wx = wx[(wx["ts_hour"] >= START_2024) & (wx["ts_hour"] < END_2024)]
        if "temp" in wx.columns:
            wx["temp"] = pd.to_numeric(wx["temp"], errors="coerce")
            wx.loc[(wx["temp"] < 0.0) | (wx["temp"] > 50.0), "temp"] = np.nan
        if "humidity_pct" in wx.columns:
            wx["humidity_pct"] = pd.to_numeric(wx["humidity_pct"], errors="coerce")
            wx.loc[(wx["humidity_pct"] < 0.0) | (wx["humidity_pct"] > 100.0), "humidity_pct"] = np.nan
        agg_map = {c: "mean" for c in missing_wx if c in wx.columns}
        if agg_map:
            wx_hr = wx.groupby(["zone", "ts_hour"], as_index=False).agg(agg_map)
            df = df.merge(wx_hr, on=["zone", "ts_hour"], how="left")

    summary_cols = [
        c
        for c in [
            "feeder_load_kw",
            "feeder_load_ratio",
            "temp",
            "temp_diff_from_med",
            "humidity_pct",
            "is_negative_kwh",
        ]
        if c in df.columns
    ]
    for c in summary_cols:
        df[c] = pd.to_numeric(df[c], errors="coerce").replace([np.inf, -np.inf], np.nan)

    if summary_cols and "anomaly_reason" in df.columns:
        print("=== Mean & Median Context by anomaly_reason ===")
        grouped = df.groupby("anomaly_reason")[summary_cols].agg(["count", "mean", "median"])
        print(grouped.to_string())

    if "anomaly_reason" not in df.columns:
        return

    anom = df[df["anomaly_reason"] != "normal"].copy()
    if "feeder_load_kw" in anom.columns:
        low_fl = anom[anom["feeder_load_kw"].notna()].nsmallest(10, "feeder_load_kw")
        print("\n=== Top 10 Anomalous Rows with Lowest Feeder Load (kW) ===")
        show_cols = [
            c
            for c in [
                "meter_id",
                "feeder_id",
                "zone",
                "ts_hour",
                "value_kwh",
                "is_negative_kwh",
                "feeder_load_kw",
                "feeder_load_ratio",
                "temp",
                "humidity_pct",
                "anomaly_reason",
            ]
            if c in low_fl.columns
        ]
        print(low_fl[show_cols].to_string(index=False))

    if "temp" in anom.columns:
        high_t = anom[anom["temp"].notna()].nlargest(10, "temp")
        print("\n=== Top 10 Anomalous Rows with Highest Temperature ===")
        show_cols = [
            c
            for c in [
                "meter_id",
                "feeder_id",
                "zone",
                "ts_hour",
                "value_kwh",
                "is_negative_kwh",
                "temp",
                "temp_diff_from_med",
                "humidity_pct",
                "anomaly_reason",
            ]
            if c in high_t.columns
        ]
        print(high_t[show_cols].to_string(index=False))


if __name__ == "__main__":
    main()
    