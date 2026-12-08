from pathlib import Path
import os
import time
import joblib
import mlflow
import numpy as np
import pandas as pd
from sqlalchemy import create_engine
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import (
    accuracy_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
)
from sklearn.pipeline import Pipeline

from app.core.config import get_settings

OUT_DIR = Path("/tmp/trial_outputs")
OUT_DIR.mkdir(parents=True, exist_ok=True)
MODEL_OUT_PATH = OUT_DIR / "anomaly_rf_pipeline.joblib"

Z_FLAG_THRESH = 3.0
LOW_Z_THRESH = -3.0
HIGH_Z_THRESH = 3.0
ZONE_LOW_SHARE_THRESH = 0.80
MIN_ZONE_METERS = 3
TRAIN_RATIO = 0.80
SPLIT_GAP_HOURS = 24
TARGET_COL = "anomaly_reason"

EXCLUDE_COLS = {
    TARGET_COL,
    "flag_high_z",
    "flag_high_rolling_z",
    "z_score_meter",
    "rolling_24h_z_score",
    "meter_mean_kwh",
    "meter_std_kwh",
    "rolling_24h_mean_kwh",
    "rolling_24h_std_kwh",
    "hod_median_kwh",
    "meter_id",
    "feeder_id",
    "zone",
    "locality",
    "category",
    "area_type",
    "ts_hour",
}


def make_imputer() -> SimpleImputer:
    try:
        return SimpleImputer(strategy="median", keep_empty_features=True)
    except TypeError:
        return SimpleImputer(strategy="median")


def main() -> None:
    t0 = time.perf_counter()
    settings = get_settings()
    db_url = os.getenv("DATABASE_URL", settings.database_url)
    mlflow_uri = os.getenv("MLFLOW_TRACKING_URI") or settings.mlflow_tracking_uri or "http://mlflow:5000"

    print("Connecting to GridSense PostgreSQL database...", flush=True)
    engine = create_engine(db_url)

    with engine.connect() as conn:
        df = pd.read_sql(
            """
            SELECT meter_id,
                   date_trunc('hour', ts_start AT TIME ZONE 'Asia/Kolkata') AS ts_hour,
                   kwh AS value_kwh,
                   CASE WHEN is_estimated THEN 1.0 ELSE 0.0 END AS est_ratio
            FROM meter_readings
            WHERE kwh IS NOT NULL
            """,
            conn,
        )
        meters = pd.read_sql("SELECT meter_id, feeder_id, category, sanctioned_kw, locality FROM meters", conn)
        feeders = pd.read_sql("SELECT feeder_id, zone, rated_kw, area_type FROM feeders", conn)
        fl = pd.read_sql(
            """
            SELECT feeder_id,
                   date_trunc('hour', ts_start AT TIME ZONE 'Asia/Kolkata') AS ts_hour,
                   AVG(load_kw) AS feeder_load_kw
            FROM clean_load
            WHERE load_kw IS NOT NULL AND load_kw >= 0
            GROUP BY 1, 2
            """,
            conn,
        )
        wx = pd.read_sql(
            """
            SELECT zone,
                   date_trunc('hour', ts_start AT TIME ZONE 'Asia/Kolkata') AS ts_hour,
                   AVG(temp_c) AS temp,
                   AVG(humidity_pct) AS humidity_pct
            FROM weather
            GROUP BY 1, 2
            """,
            conn,
        )

    print(f"Loaded {len(df):,} hourly readings from PostgreSQL.", flush=True)

    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()
    meters["meter_id"] = meters["meter_id"].astype("string").str.strip().str.upper()
    meters["feeder_id"] = meters["feeder_id"].astype("string").str.strip().str.upper()
    feeders["feeder_id"] = feeders["feeder_id"].astype("string").str.strip().str.upper()
    feeders["zone"] = feeders["zone"].astype("string").str.strip().str.upper()
    fl["feeder_id"] = fl["feeder_id"].astype("string").str.strip().str.upper()
    wx["zone"] = wx["zone"].astype("string").str.strip().str.upper()

    df = df.merge(meters, on="meter_id", how="left")
    df = df.merge(feeders, on="feeder_id", how="left")

    if not fl.empty:
        feeder_med = fl.groupby("feeder_id")["feeder_load_kw"].median().rename("feeder_med_load_kw")
        fl = fl.merge(feeder_med, on="feeder_id", how="left")
        fl["feeder_load_ratio"] = np.where(
            fl["feeder_med_load_kw"] > 0,
            fl["feeder_load_kw"] / fl["feeder_med_load_kw"],
            1.0,
        )
        df = df.merge(fl[["feeder_id", "ts_hour", "feeder_load_kw", "feeder_load_ratio"]], on=["feeder_id", "ts_hour"], how="left")

    if not wx.empty:
        wx.loc[(wx["temp"] < 0.0) | (wx["temp"] > 50.0), "temp"] = np.nan
        wx.loc[(wx["humidity_pct"] < 0.0) | (wx["humidity_pct"] > 100.0), "humidity_pct"] = np.nan
        z_med = wx.groupby("zone")["temp"].median().rename("zone_med_temp")
        wx = wx.merge(z_med, on="zone", how="left")
        wx["temp_diff_from_med"] = wx["temp"] - wx["zone_med_temp"]
        df = df.merge(wx[["zone", "ts_hour", "temp", "humidity_pct", "temp_diff_from_med"]], on=["zone", "ts_hour"], how="left")

    df = df.sort_values(["meter_id", "ts_hour"]).reset_index(drop=True)
    df["is_negative_kwh"] = (df["value_kwh"] < 0).fillna(False).astype("int8")
    df["is_zero_kwh"] = (df["value_kwh"] == 0).astype("int8")
    df["hour_of_day"] = df["ts_hour"].dt.hour.astype("int8")
    df["day_of_week"] = df["ts_hour"].dt.day_of_week.astype("int8")
    df["is_weekend"] = df["day_of_week"].isin([5, 6]).astype("int8")

    g_meter = df.groupby("meter_id", sort=False)["value_kwh"]
    df["diff_prev_1h"] = g_meter.diff().fillna(0.0)
    df["rolling_24h_mean_kwh"] = g_meter.rolling(window=24, min_periods=1).mean().reset_index(level=0, drop=True)
    df["rolling_24h_std_kwh"] = g_meter.rolling(window=24, min_periods=2).std().reset_index(level=0, drop=True)
    df["rolling_24h_z_score"] = (
        (df["value_kwh"] - df["rolling_24h_mean_kwh"]) / df["rolling_24h_std_kwh"].replace(0, np.nan)
    ).fillna(0.0)

    meter_stats = df.groupby("meter_id")["value_kwh"].agg(["mean", "std"]).rename(
        columns={"mean": "meter_mean_kwh", "std": "meter_std_kwh"}
    )
    df = df.merge(meter_stats, on="meter_id", how="left")
    df["z_score_meter"] = (
        (df["value_kwh"] - df["meter_mean_kwh"]) / df["meter_std_kwh"].replace(0, np.nan)
    ).fillna(0.0)

    hod_stats = df.groupby(["meter_id", "hour_of_day"])["value_kwh"].median().rename("hod_median_kwh").reset_index()
    df = df.merge(hod_stats, on=["meter_id", "hour_of_day"], how="left")
    df["hod_ratio"] = np.where(
        df["hod_median_kwh"] > 0,
        df["value_kwh"] / df["hod_median_kwh"],
        np.where(df["value_kwh"] > 0, np.nan, 1.0),
    )

    low_z_mask = (df["z_score_meter"] <= LOW_Z_THRESH) | (df["rolling_24h_z_score"] <= LOW_Z_THRESH)
    high_z_mask = (df["z_score_meter"] >= HIGH_Z_THRESH) | (df["rolling_24h_z_score"] >= HIGH_Z_THRESH)
    neg_kwh_mask = df["is_negative_kwh"] == 1
    is_anom = low_z_mask | high_z_mask | neg_kwh_mask

    feeder_low_cnt = low_z_mask.groupby([df["feeder_id"], df["ts_hour"]], dropna=False).transform("sum")
    zone_grp = df.groupby(["zone", "ts_hour"], dropna=False)
    zone_low_cnt = low_z_mask.groupby([df["zone"], df["ts_hour"]], dropna=False).transform("sum")
    zone_total_cnt = zone_grp["meter_id"].transform("count")
    zone_low_share = np.where(zone_total_cnt > 0, zone_low_cnt / zone_total_cnt, 0.0)
    zone_wide_drop = (zone_total_cnt >= MIN_ZONE_METERS) & (zone_low_share >= ZONE_LOW_SHARE_THRESH)

    feeder_load_ratio = df["feeder_load_ratio"].fillna(1.0) if "feeder_load_ratio" in df.columns else pd.Series(1.0, index=df.index)
    outage_context = zone_wide_drop | (feeder_low_cnt >= 3) | (feeder_load_ratio <= 0.4)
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
    choices = [
        "normal",
        "negative_or_reverse_kwh",
        "estimation_heavy_anomaly",
        "possible_power_outage",
        "possible_tampering_or_meter_drop",
        "weather_related_spike",
        "unexplained_high_spike",
    ]
    df[TARGET_COL] = np.select(conditions, choices, default="other_anomaly")

    df = df.sort_values(["ts_hour", "meter_id"]).reset_index(drop=True)
    unique_hours = df["ts_hour"].drop_duplicates().sort_values().reset_index(drop=True)
    cutoff_idx = max(1, min(len(unique_hours) - 1, int(len(unique_hours) * TRAIN_RATIO)))
    train_end_ts = unique_hours.iloc[cutoff_idx - 1]
    test_start_ts = train_end_ts + pd.Timedelta(hours=SPLIT_GAP_HOURS)

    train_df = df[df["ts_hour"] <= train_end_ts].copy()
    normal_train = train_df[train_df[TARGET_COL] == "normal"]
    anom_train = train_df[train_df[TARGET_COL] != "normal"]
    if len(normal_train) > 200_000:
        normal_train = normal_train.sample(n=200_000, random_state=42)
    train_df = pd.concat([normal_train, anom_train], ignore_index=True)

    test_df = df[df["ts_hour"] >= test_start_ts].copy()

    feature_cols = [
        c for c in df.columns
        if c not in EXCLUDE_COLS and pd.api.types.is_numeric_dtype(df[c])
    ]
    print(f"Training RandomForest on {len(train_df):,} rows with {len(feature_cols)} features: {feature_cols}", flush=True)

    X_train = train_df[feature_cols].replace([np.inf, -np.inf], np.nan)
    y_train = train_df[TARGET_COL].astype(str)

    X_test = test_df[feature_cols].replace([np.inf, -np.inf], np.nan)
    y_test = test_df[TARGET_COL].astype(str)

    known_labels = set(y_train.unique())
    test_mask = y_test.isin(known_labels)
    X_test = X_test.loc[test_mask]
    y_test = y_test.loc[test_mask]

    rf_pipe = Pipeline([
        ("imputer", make_imputer()),
        ("rf", RandomForestClassifier(
            n_estimators=100,
            max_depth=12,
            min_samples_leaf=20,
            class_weight="balanced",
            n_jobs=-1,
            random_state=42,
        )),
    ])
    rf_pipe.fit(X_train, y_train)

    artifact = {
        "pipeline": rf_pipe,
        "feature_cols": feature_cols,
        "classes": list(rf_pipe.named_steps["rf"].classes_),
    }
    joblib.dump(artifact, MODEL_OUT_PATH)

    y_pred = rf_pipe.predict(X_test)
    elapsed_sec = time.perf_counter() - t0
    print(f"\nCompleted in {elapsed_sec:.1f}s", flush=True)
    print("\nClassification Report (Holdout Test Set):")
    print(classification_report(y_test, y_pred, digits=4, zero_division=0))

    mlflow.set_tracking_uri(mlflow_uri)
    mlflow.set_experiment("gridsense-hourly-rf-outlier")

    with mlflow.start_run(run_name="rf-from-postgres-v1"):
        mlflow.log_params({
            "model": "RandomForestClassifier",
            "data_source": "postgres.meter_readings",
            "n_estimators": 100,
            "max_depth": 12,
            "min_samples_leaf": 20,
            "class_weight": "balanced",
            "num_features": len(feature_cols),
        })
        mlflow.log_metrics({
            "test_accuracy": float(accuracy_score(y_test, y_pred)),
            "test_f1_weighted": float(f1_score(y_test, y_pred, average="weighted", zero_division=0)),
            "test_precision_weighted": float(precision_score(y_test, y_pred, average="weighted", zero_division=0)),
            "test_recall_weighted": float(recall_score(y_test, y_pred, average="weighted", zero_division=0)),
            "train_rows": int(len(train_df)),
            "test_rows": int(len(X_test)),
            "runtime_seconds": round(elapsed_sec, 2),
        })
        mlflow.log_artifact(str(MODEL_OUT_PATH))
        print("Logged metrics and model artifact to MLflow successfully!", flush=True)


if __name__ == "__main__":
    main()
