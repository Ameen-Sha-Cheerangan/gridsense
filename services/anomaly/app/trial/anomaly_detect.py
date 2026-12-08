from pathlib import Path
import argparse
import joblib
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = BASE_DIR / "outputs"
DEFAULT_MODEL_PATH = OUT_DIR / "anomaly_rf_pipeline.joblib"
DEFAULT_PRED_OUT = OUT_DIR / "new_anomaly_predictions.csv"
DEFAULT_SUMMARY_OUT = OUT_DIR / "new_meter_anomaly_summary.csv"

METADATA_CANDIDATES = [
    "zone",
    "zone_name",
    "locality",
    "category",
    "consumer_category",
    "area_type",
    "feeder_id",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Clean, preprocess, and detect anomalies on new meter data using a pre-trained model."
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Path to the new meter dataset CSV.",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Optional start date filter (inclusive), e.g., 2024-10-01.",
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=DEFAULT_MODEL_PATH,
        help="Path to the saved trained model (.joblib).",
    )
    parser.add_argument(
        "--pred-out",
        type=Path,
        default=DEFAULT_PRED_OUT,
        help="Output CSV path for row-level predictions.",
    )
    parser.add_argument(
        "--summary-out",
        type=Path,
        default=DEFAULT_SUMMARY_OUT,
        help="Output CSV path for the meter anomaly summary.",
    )
    return parser.parse_args()


def to_ist_series(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata")


def preprocess_new_data(df: pd.DataFrame, start_date: str | None = None) -> pd.DataFrame:
    """
    Clean incoming meter readings and compute features aligned with
    sanitize_data.py and part4.py.
    """
    out = df.copy()

    if "meter_id" not in out.columns:
        raise ValueError("Input dataset is missing required 'meter_id' column.")
    out["meter_id"] = out["meter_id"].astype("string").str.strip().str.upper()

    ts_col = next((c for c in ["ts_hour", "timestamp", "reading_ts"] if c in out.columns), None)
    if ts_col is None:
        raise ValueError("Input dataset is missing a timestamp column ('ts_hour', 'timestamp', or 'reading_ts').")

    out["ts_hour"] = to_ist_series(out[ts_col]).dt.floor("h")
    out = out.dropna(subset=["meter_id", "ts_hour"]).copy()

    if start_date:
        start_ts = pd.to_datetime(start_date, errors="coerce")
        if pd.isna(start_ts):
            raise ValueError(f"Invalid --start-date value: {start_date}")
        if start_ts.tzinfo is None:
            start_ts = start_ts.tz_localize("Asia/Kolkata")
        else:
            start_ts = start_ts.tz_convert("Asia/Kolkata")
        out = out[out["ts_hour"] >= start_ts].copy()

    out = out.sort_values(["meter_id", "ts_hour"]).reset_index(drop=True)

    if "value_kwh" in out.columns:
        out["value_kwh"] = pd.to_numeric(out["value_kwh"], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        if "is_negative_kwh" not in out.columns:
            out["is_negative_kwh"] = (out["value_kwh"] < 0).fillna(False).astype("int8")
        else:
            out["is_negative_kwh"] = (
                out["is_negative_kwh"]
                .fillna((out["value_kwh"] < 0).fillna(False))
                .astype("int8")
            )

    if "hour_of_day" not in out.columns:
        out["hour_of_day"] = out["ts_hour"].dt.hour.astype("int8")
    if "day_of_week" not in out.columns:
        out["day_of_week"] = out["ts_hour"].dt.day_of_week.astype("int8")
    if "is_weekend" not in out.columns:
        out["is_weekend"] = out["day_of_week"].isin([5, 6]).astype("int8")

    if "value_kwh" in out.columns:
        if "is_zero_kwh" not in out.columns:
            out["is_zero_kwh"] = (out["value_kwh"] == 0).astype("int8")

        if "diff_prev_1h" not in out.columns:
            out["diff_prev_1h"] = (
                out.groupby("meter_id", sort=False)["value_kwh"].diff().fillna(0.0)
            )

        if "hod_ratio" not in out.columns:
            hod_med = out.groupby(["meter_id", "hour_of_day"])["value_kwh"].transform("median")
            out["hod_ratio"] = np.where(
                hod_med > 0,
                out["value_kwh"] / hod_med,
                np.where(out["value_kwh"] > 0, np.nan, 1.0),
            )

    if "est_ratio" not in out.columns:
        if {"estimated_row_count", "raw_row_count"}.issubset(out.columns):
            out["est_ratio"] = np.where(
                out["raw_row_count"] > 0,
                out["estimated_row_count"] / out["raw_row_count"],
                0.0,
            )
        else:
            out["est_ratio"] = 0.0

    return out


def main() -> None:
    args = parse_args()

    if not args.model.exists():
        raise FileNotFoundError(f"Trained model not found at {args.model}.")
    if not args.input.exists():
        raise FileNotFoundError(f"New dataset not found at {args.input}.")

    bundle = joblib.load(args.model)
    if isinstance(bundle, dict):
        model = bundle["pipeline"]
        feature_cols = bundle.get("feature_cols")
        classes = list(bundle.get("classes", model.classes_))
    else:
        model = bundle
        feature_cols = getattr(model, "feature_names_in_", None)
        classes = list(model.classes_)

    if feature_cols is None:
        raise ValueError(
            "Saved model does not include feature_cols. Save a dict with "
            "{'pipeline': rf_pipe, 'feature_cols': feature_cols, 'classes': ...}."
        )

    raw_df = pd.read_csv(args.input)
    df = preprocess_new_data(raw_df, start_date=args.start_date)

    if df.empty:
        print("No rows remaining after cleaning and date filtering.")
        return

    missing_cols = [c for c in feature_cols if c not in df.columns]
    if missing_cols:
        print(
            f"Warning: {len(missing_cols)} model features are missing after preprocessing "
            f"(will be imputed as NaN): {missing_cols}"
        )

    X_new = pd.DataFrame(index=df.index)
    for col in feature_cols:
        X_new[col] = pd.to_numeric(df[col], errors="coerce") if col in df.columns else np.nan
    X_new = X_new.replace([np.inf, -np.inf], np.nan)

    y_pred = model.predict(X_new)
    proba = model.predict_proba(X_new)
    class_to_idx = {label: idx for idx, label in enumerate(classes)}
    confidence = [
        float(proba[i, class_to_idx[label]]) if label in class_to_idx else np.nan
        for i, label in enumerate(y_pred)
    ]

    meta_cols = [c for c in METADATA_CANDIDATES if c in df.columns]

    pred_df = pd.DataFrame({
        "meter_id": df["meter_id"].values,
        "ts_hour": df["ts_hour"].values,
        "predicted_anomaly_reason": y_pred,
        "prediction_confidence": np.round(confidence, 4),
    })
    if "value_kwh" in df.columns:
        pred_df["value_kwh"] = df["value_kwh"].values
    for col in meta_cols:
        pred_df[col] = df[col].values

    args.pred_out.parent.mkdir(parents=True, exist_ok=True)
    args.summary_out.parent.mkdir(parents=True, exist_ok=True)

    pred_df.to_csv(args.pred_out, index=False)
    print(f"Saved row-level predictions -> {args.pred_out}")

    flagged_df = pred_df[pred_df["predicted_anomaly_reason"] != "normal"].copy()
    group_cols = ["meter_id", *meta_cols, "predicted_anomaly_reason"]

    if not flagged_df.empty:
        summary_df = (
            flagged_df.groupby(group_cols, dropna=False, as_index=False)
            .agg(
                predicted_count=("ts_hour", "count"),
                mean_confidence=("prediction_confidence", "mean"),
                first_ts=("ts_hour", "min"),
                last_ts=("ts_hour", "max"),
            )
            .sort_values(["predicted_count", "meter_id"], ascending=[False, True])
        )
        summary_df["mean_confidence"] = summary_df["mean_confidence"].round(4)
    else:
        summary_df = pd.DataFrame(
            columns=[*group_cols, "predicted_count", "mean_confidence", "first_ts", "last_ts"]
        )

    summary_df.to_csv(args.summary_out, index=False)
    print(f"Saved anomaly summary CSV -> {args.summary_out}")
    if not summary_df.empty:
        print(summary_df.head(25).to_string(index=False))


if __name__ == "__main__":
    main()
    