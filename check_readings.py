from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
READINGS_DIR = BASE_DIR / "data" / "meter_readings_raw"
METERS_PATH = BASE_DIR / "data" / "meters.csv"


def main() -> None:
    if not READINGS_DIR.exists():
        raise FileNotFoundError(f"Readings directory not found: {READINGS_DIR}")

    reading_files = sorted(READINGS_DIR.glob("*.csv"))
    if not reading_files:
        raise FileNotFoundError(f"No CSV files found in {READINGS_DIR}")

    raw = pd.concat(
        [pd.read_csv(f, usecols=["meter_id", "reading_ts"]) for f in reading_files],
        ignore_index=True,
    )
    raw["meter_id_clean"] = raw["meter_id"].astype("string").str.strip().str.upper()

    ts_utc = pd.to_datetime(raw["reading_ts"], format="mixed", utc=True, errors="coerce")
    bad_ts = raw.loc[ts_utc.isna(), "reading_ts"].astype("string").str.strip()
    print("Top 15 unparseable reading_ts examples:")
    print(bad_ts.value_counts(dropna=False).head(15))

    valid_ts = ts_utc.dropna().dt.tz_convert("Asia/Kolkata")
    print("\nMinute values across valid timestamps:")
    print(valid_ts.dt.minute.value_counts().head(10))

    if not METERS_PATH.exists():
        raise FileNotFoundError(f"Meters file not found: {METERS_PATH}")

    meters = pd.read_csv(METERS_PATH, usecols=["meter_id"])
    meters["meter_id_clean"] = meters["meter_id"].astype("string").str.strip().str.upper()

    in_readings = set(raw["meter_id_clean"].dropna())
    in_meters = set(meters["meter_id_clean"].dropna())
    unmatched = sorted(in_readings - in_meters)
    print(f"\nMeters in readings: {len(in_readings)} | Meters in meters.csv: {len(in_meters)}")
    print(f"In readings but NOT in meters.csv: {len(unmatched)}")
    print("Sample unmatched meter_ids:", unmatched[:10])


if __name__ == "__main__":
    main()
    