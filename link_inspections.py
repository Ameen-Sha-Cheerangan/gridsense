from pathlib import Path
import argparse
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

DEFAULT_PREDICTIONS_PATH = OUT_DIR / "test_anomaly_predictions.csv"
INSPECTIONS_PATH = DATA_DIR / "inspections.csv"
DEFAULT_OUTPUT_PATH = OUT_DIR / "flagged_inspected_anomalies.csv"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Link flagged anomalies occurring on or before a meter's inspection date."
    )
    parser.add_argument(
        "--predictions",
        type=Path,
        default=DEFAULT_PREDICTIONS_PATH,
        help="Path to prediction CSV (default: outputs/test_anomaly_predictions.csv)",
    )
    parser.add_argument(
        "--inspections",
        type=Path,
        default=INSPECTIONS_PATH,
        help="Path to inspections.csv (default: data/inspections.csv)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Path for linked output CSV (default: outputs/flagged_inspected_anomalies.csv)",
    )
    parser.add_argument(
        "--first-inspection-only",
        action="store_true",
        help="Keep only the earliest inspection on or after each anomaly row to prevent row multiplication.",
    )
    return parser.parse_args()


def to_ist_date(series: pd.Series) -> pd.Series:
    parsed = pd.to_datetime(series, format="mixed", utc=True, errors="coerce")
    return parsed.dt.tz_convert("Asia/Kolkata").dt.date


def find_prediction_label_col(df: pd.DataFrame) -> str:
    candidates = ["predicted_anomaly_reason", "anomaly_reason", "predicted_label", "prediction"]
    for col in candidates:
        if col in df.columns:
            return col
    raise KeyError(
        f"Could not find a prediction label column in columns: {list(df.columns)}"
    )


def main() -> None:
    args = parse_args()

    if not args.predictions.exists():
        raise FileNotFoundError(f"Predictions file not found: {args.predictions}")
    if not args.inspections.exists():
        raise FileNotFoundError(f"Inspections file not found: {args.inspections}")

    pred = pd.read_csv(args.predictions)
    insp = pd.read_csv(args.inspections)

    for req_col, name in [("meter_id", "predictions"), ("ts_hour", "predictions")]:
        if req_col not in pred.columns:
            raise KeyError(f"Missing required column '{req_col}' in {name}: {list(pred.columns)}")
    for req_col, name in [("meter_id", "inspections"), ("inspected_on", "inspections")]:
        if req_col not in insp.columns:
            raise KeyError(f"Missing required column '{req_col}' in {name}: {list(insp.columns)}")

    pred["meter_id"] = pred["meter_id"].astype("string").str.strip().str.upper()
    insp["meter_id"] = insp["meter_id"].astype("string").str.strip().str.upper()

    pred["anomaly_date"] = to_ist_date(pred["ts_hour"])
    insp["inspected_date"] = to_ist_date(insp["inspected_on"])

    bad_pred_dates = int(pred["anomaly_date"].isna().sum())
    bad_insp_dates = int(insp["inspected_date"].isna().sum())
    if bad_pred_dates > 0:
        print(f"Warning: {bad_pred_dates} rows in predictions had unparseable ts_hour values.")
    if bad_insp_dates > 0:
        print(f"Warning: {bad_insp_dates} rows in inspections had unparseable inspected_on values.")

    label_col = find_prediction_label_col(pred)
    norm_labels = pred[label_col].astype("string").str.strip().str.lower()
    flagged = pred[norm_labels.notna() & (norm_labels != "normal") & pred["anomaly_date"].notna()].copy()

    insp_valid = insp[insp["inspected_date"].notna()].copy()

    linked = flagged.merge(
        insp_valid,
        on="meter_id",
        how="inner",
        suffixes=("_pred", "_insp"),
    )
    linked = linked[linked["anomaly_date"] <= linked["inspected_date"]].copy()

    anomaly_dt = pd.to_datetime(linked["anomaly_date"])
    inspected_dt = pd.to_datetime(linked["inspected_date"])
    linked["days_to_inspection"] = (inspected_dt - anomaly_dt).dt.days

    sort_cols = ["meter_id", "ts_hour", "days_to_inspection"] if "ts_hour" in linked.columns else ["meter_id", "anomaly_date", "days_to_inspection"]
    linked = linked.sort_values(
        by=sort_cols,
        ascending=[True] * len(sort_cols),
    )

    if args.first_inspection_only:
        subset_cols = ["meter_id", "ts_hour"] if "ts_hour" in linked.columns else ["meter_id", "anomaly_date"]
        linked = linked.drop_duplicates(subset=subset_cols, keep="first").copy()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    linked.to_csv(args.output, index=False)

    print(f"Flagged non-normal rows examined: {len(flagged)}")
    print(f"Linked anomaly-inspection rows (anomaly_date <= inspected_date): {len(linked)}")
    print(f"Unique meters linked: {linked['meter_id'].nunique()}")
    print(f"Saved linked anomalies to: {args.output}")

    if not linked.empty:
        if "outcome" in linked.columns:
            print("\n=== Linked Rows by Inspection Outcome ===")
            print(linked["outcome"].value_counts(dropna=False).to_string())

        print("\n=== Linked Rows by Predicted Anomaly Reason ===")
        print(linked[label_col].value_counts(dropna=False).to_string())

        preview_cols = [
            c
            for c in [
                "meter_id",
                "ts_hour",
                "anomaly_date",
                label_col,
                "inspection_id",
                "inspected_on",
                "outcome",
                "days_to_inspection",
            ]
            if c in linked.columns
        ]
        print("\n=== Sample Linked Rows ===")
        print(linked[preview_cols].head(15).to_string(index=False))


if __name__ == "__main__":
    main()
    