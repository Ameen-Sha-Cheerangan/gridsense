from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
READINGS_DIR = DATA_DIR / "meter_readings_raw"

STANDALONE_FILES = {
    "meters": "meters.csv",
    "feeders": "feeders.csv",
    "inspections": "inspections.csv",
    "weather_raw": "weather_raw.csv",
    "feeder_load_raw": "feeder_load_raw.csv",
}


def inspect_csv(label: str, file_path: Path) -> int:
    print("=" * 60)
    print(f"{label} -> {file_path}")
    if not file_path.exists():
        print("  Status: MISSING")
        return 0

    size_mb = file_path.stat().st_size / (1024 * 1024)
    row_count = sum(len(chunk) for chunk in pd.read_csv(file_path, chunksize=250_000))
    sample = pd.read_csv(file_path, nrows=3)

    print(f"  Size: {size_mb:.2f} MB | Rows: {row_count:,}")
    print(f"  Columns: {list(sample.columns)}")
    print(sample.head(2).to_string(index=False))
    return row_count


total_readings_rows = 0
if READINGS_DIR.exists():
    monthly_csvs = sorted(READINGS_DIR.glob("*.csv"))
    print(f"Found {len(monthly_csvs)} CSV files in {READINGS_DIR}")
    for csv_path in monthly_csvs:
        total_readings_rows += inspect_csv("monthly_reading", csv_path)
else:
    print(f"Subfolder not found: {READINGS_DIR}")

print("=" * 60)
print(f"TOTAL monthly reading rows: {total_readings_rows:,}")

for label, fname in STANDALONE_FILES.items():
    inspect_csv(label, DATA_DIR / fname)
    