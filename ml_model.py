from pathlib import Path
import time
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import classification_report, confusion_matrix
from sklearn.pipeline import Pipeline

BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "outputs"
DATA_PATH = OUT_DIR / "readings_anomaly_classified.csv"
MODEL_OUT_PATH = OUT_DIR / "anomaly_rf_pipeline.joblib"
PRED_OUT_PATH = OUT_DIR / "test_anomaly_predictions.csv"
SUMMARY_OUT_PATH = OUT_DIR / "meter_anomaly_summary.csv"

TARGET_COL = "anomaly_reason"
TRAIN_RATIO = 0.80
SPLIT_GAP_HOURS = 24

METADATA_CANDIDATES = [
    "zone",
    "zone_name",
    "locality",
    "category",
    "consumer_category",
    "area_type",
    "feeder_id",
]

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
    "zone_name",
    "locality",
    "category",
    "consumer_category",
    "area_type",
    "ts_hour",
    "timestamp",
}


def parse_ist_series(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata")


def make_imputer() -> SimpleImputer:
    try:
        return SimpleImputer(strategy="median", keep_empty_features=True)
    except TypeError:
        return SimpleImputer(strategy="median")


def main() -> None:
    t0 = time.perf_counter()
    if not DATA_PATH.exists():
        raise FileNotFoundError(f"Missing {DATA_PATH}.")

    df = pd.read_csv(DATA_PATH)
    df["meter_id"] = df["meter_id"].astype("string").str.strip().str.upper()
    df["ts_hour"] = parse_ist_series(df["ts_hour"])
    df = (
        df.dropna(subset=["ts_hour", TARGET_COL])
        .sort_values(["ts_hour", "meter_id"])
        .reset_index(drop=True)
    )

    if df.empty:
        raise ValueError(f"No valid rows remaining after dropping missing ts_hour or {TARGET_COL}.")

    unique_hours = df["ts_hour"].drop_duplicates().sort_values().reset_index(drop=True)
    cutoff_idx = max(1, min(len(unique_hours) - 1, int(len(unique_hours) * TRAIN_RATIO)))
    train_end_ts = unique_hours.iloc[cutoff_idx - 1]
    test_start_ts = train_end_ts + pd.Timedelta(hours=SPLIT_GAP_HOURS)

    train_df = df[df["ts_hour"] <= train_end_ts].copy()
    test_df = df[df["ts_hour"] >= test_start_ts].copy()

    print(
        f"Time split -> Train: {train_df['ts_hour'].min()} .. {train_df['ts_hour'].max()} ({len(train_df):,} rows) | "
        f"Gap: {SPLIT_GAP_HOURS}h | "
        f"Test: {test_df['ts_hour'].min()} .. {test_df['ts_hour'].max()} ({len(test_df):,} rows)",
        flush=True,
    )

    feature_cols = [
        c for c in df.columns
        if c not in EXCLUDE_COLS and pd.api.types.is_numeric_dtype(df[c])
    ]
    if not feature_cols:
        raise ValueError("No numeric feature columns available for training.")

    print(f"Using {len(feature_cols)} numeric features: {feature_cols}", flush=True)

    X_train = train_df[feature_cols].replace([np.inf, -np.inf], np.nan)
    y_train = train_df[TARGET_COL].astype(str)

    X_test = test_df[feature_cols].replace([np.inf, -np.inf], np.nan)
    y_test = test_df[TARGET_COL].astype(str)

    known_labels = set(y_train.unique())
    test_mask = y_test.isin(known_labels)
    dropped_unseen = int((~test_mask).sum())
    if dropped_unseen > 0:
        unseen_vals = sorted(set(y_test[~test_mask].unique()))
        print(
            f"Warning: Excluding {dropped_unseen:,} test rows with labels unseen in train: {unseen_vals}",
            flush=True,
        )

    test_eval_df = test_df.loc[test_mask].copy()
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

    print("Training RandomForestClassifier pipeline...", flush=True)
    rf_pipe.fit(X_train, y_train)

    artifact = {
        "pipeline": rf_pipe,
        "feature_cols": feature_cols,
        "classes": list(rf_pipe.named_steps["rf"].classes_),
    }
    joblib.dump(artifact, MODEL_OUT_PATH)
    print(f"Saved model artifact -> {MODEL_OUT_PATH}", flush=True)

    y_pred = rf_pipe.predict(X_test)
    print(f"\nCompleted in {time.perf_counter() - t0:.1f}s", flush=True)
    print("\nClassification Report (Holdout Test Set):")
    print(classification_report(y_test, y_pred, digits=4, zero_division=0))

    labels_present = sorted(set(y_test.unique()) | set(y_pred))
    print("Confusion Matrix (rows=actual, cols=predicted):")
    print(
        pd.DataFrame(
            confusion_matrix(y_test, y_pred, labels=labels_present),
            index=labels_present,
            columns=labels_present,
        ).to_string()
    )

    pred_df = pd.DataFrame({
        "meter_id": test_eval_df["meter_id"].values,
        "ts_hour": test_eval_df["ts_hour"].values,
        "actual_anomaly_reason": y_test.values,
        "predicted_anomaly_reason": y_pred,
    })
    meta_cols = [c for c in METADATA_CANDIDATES if c in test_eval_df.columns]
    for col in meta_cols:
        pred_df[col] = test_eval_df[col].values
    pred_df["matched_actual"] = (
        pred_df["actual_anomaly_reason"] == pred_df["predicted_anomaly_reason"]
    ).astype(int)
    pred_df.to_csv(PRED_OUT_PATH, index=False)

    flagged_df = pred_df[pred_df["predicted_anomaly_reason"] != "normal"].copy()
    group_cols = ["meter_id", *meta_cols, "predicted_anomaly_reason"]
    if not flagged_df.empty:
        meter_summary = (
            flagged_df.groupby(group_cols, dropna=False, as_index=False)
            .agg(
                predicted_count=("ts_hour", "count"),
                matched_actual_count=("matched_actual", "sum"),
                first_ts=("ts_hour", "min"),
                last_ts=("ts_hour", "max"),
            )
            .sort_values(["predicted_count", "meter_id"], ascending=[False, True])
        )
    else:
        meter_summary = pd.DataFrame(
            columns=[*group_cols, "predicted_count", "matched_actual_count", "first_ts", "last_ts"]
        )
    meter_summary.to_csv(SUMMARY_OUT_PATH, index=False)
    print(f"Saved test summary CSV -> {SUMMARY_OUT_PATH}", flush=True)


if __name__ == "__main__":
    main()
    