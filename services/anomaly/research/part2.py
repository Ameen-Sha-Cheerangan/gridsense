from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
READINGS_DIR = BASE_DIR / "data" / "meter_readings_raw"
OUT_DIR = BASE_DIR / "outputs"
OUT_DIR.mkdir(exist_ok=True)

monthly_files = sorted(READINGS_DIR.glob("*.csv"))
raw = pd.concat(
    [pd.read_csv(f).assign(source_file=f.name) for f in monthly_files],
    ignore_index=True,
)
print(f"Total raw rows loaded: {len(raw):,}")

raw["meter_id"] = raw["meter_id"].astype("string").str.strip().str.upper()
for col in ["unit", "quality"]:
    if col in raw.columns:
        raw[col] = raw[col].astype("string").str.strip()

print("\nDistinct 'unit' values:")
print(raw["unit"].value_counts(dropna=False))

print("\nDistinct 'quality' values:")
print(raw["quality"].value_counts(dropna=False))

ts_str = raw["reading_ts"].astype("string").str.strip()

ts_aware = pd.to_datetime(ts_str, format="ISO8601", utc=True, errors="coerce")
ts_aware = ts_aware.dt.tz_convert("Asia/Kolkata")

needs_naive = ts_aware.isna()
ts_naive = pd.to_datetime(
    ts_str.loc[needs_naive],
    format="%d/%m/%Y %H:%M",
    errors="coerce",
).dt.tz_localize("Asia/Kolkata", nonexistent="shift_forward", ambiguous="NaT")

ts_final = ts_aware.copy()
ts_final.loc[needs_naive] = ts_naive

raw["ts_parsed"] = ts_final
raw["ts_hour"] = raw["ts_parsed"].dt.floor("h")

print(f"\nUnparseable 'reading_ts' rows: {raw['ts_parsed'].isna().sum():,}")
print(f"Timestamp range: {raw['ts_parsed'].min()} -> {raw['ts_parsed'].max()}")

raw["value_num"] = pd.to_numeric(raw["value"], errors="coerce")
unit_lower = raw["unit"].str.lower()

raw["value_kwh"] = raw["value_num"]
raw.loc[unit_lower == "wh", "value_kwh"] = raw.loc[unit_lower == "wh", "value_num"] / 1000.0

valid = raw.dropna(subset=["meter_id", "ts_hour", "value_kwh"]).copy()
valid["is_quality_e"] = valid["quality"].eq("E").fillna(False).to_numpy(dtype="int64")

clean = (
    valid.groupby(["meter_id", "ts_hour"], as_index=False, sort=False)
    .agg(
        value_kwh=("value_kwh", "sum"),
        raw_row_count=("value_kwh", "size"),
        estimated_row_count=("is_quality_e", "sum"),
    )
)

clean["has_quality_e"] = clean["estimated_row_count"] > 0
clean = clean.sort_values(["meter_id", "ts_hour"]).reset_index(drop=True)

print(f"\nHourly rows in cleaned table: {len(clean):,}")
print(f"Hours with multiple raw rows summed: {(clean['raw_row_count'] > 1).sum():,}")

expected_hours = pd.date_range(
    start=clean["ts_hour"].min(),
    end=clean["ts_hour"].max(),
    freq="h",
    tz="Asia/Kolkata",
)
n_expected_hours = len(expected_hours)
hours_per_meter = clean.groupby("meter_id")["ts_hour"].nunique()
missing_per_meter = n_expected_hours - hours_per_meter

print(f"\nUnique meters: {len(hours_per_meter):,} | Expected hours in span: {n_expected_hours:,}")
print("Missing hours per meter (min / median / max):")
print(missing_per_meter.agg(["min", "median", "max"]))

out_file = OUT_DIR / "readings_clean_hourly.csv"
clean.to_csv(out_file, index=False)
print(f"\nSaved cleaned CSV to: {out_file}")
