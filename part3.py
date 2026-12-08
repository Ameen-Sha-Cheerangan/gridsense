from pathlib import Path
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUT_DIR = BASE_DIR / "outputs"

files = {
    "meters": DATA_DIR / "meters.csv",
    "feeders": DATA_DIR / "feeders.csv",
    "feeder_load_raw": DATA_DIR / "feeder_load_raw.csv",
    "weather_raw": DATA_DIR / "weather_raw.csv",
    "inspections": DATA_DIR / "inspections.csv",
}

readings_path = OUT_DIR / "readings_clean_hourly.csv"
readings_meters = set()
if readings_path.exists():
    r_ids = pd.read_csv(readings_path, usecols=["meter_id"])
    readings_meters = set(r_ids["meter_id"].astype("string").str.strip().str.upper().dropna())

for name, path in files.items():
    print("=" * 60)
    print(f"FILE: {name} ({path.name})")
    if not path.exists():
        print("  -> File not found.")
        continue

    df = pd.read_csv(path)
    print(f"  Shape: {df.shape[0]:,} rows x {df.shape[1]} columns")
    print(f"  Columns: {list(df.columns)}")
    print("  Missing values per column:")
    missing = df.isna().sum()
    print(missing[missing > 0].to_string() if (missing > 0).any() else "    None")

    for col in df.columns:
        col_l = col.lower()
        if any(k in col_l for k in ["ts", "time", "date", "_on", "_at"]):
            parsed = pd.to_datetime(df[col], utc=True, errors="coerce")
            valid_n = parsed.notna().sum()
            if valid_n > 0:
                parsed_ist = parsed.dt.tz_convert("Asia/Kolkata")
                print(
                    f"  Date/time '{col}': {valid_n:,}/{len(df):,} parsed | "
                    f"{parsed_ist.min()} -> {parsed_ist.max()}"
                )

    if "meter_id" in df.columns:
        m_clean = df["meter_id"].astype("string").str.strip().str.upper()
        uniq_m = set(m_clean.dropna())
        print(f"  Unique meter_id: {len(uniq_m):,} | Duplicate rows on meter_id: {m_clean.dropna().duplicated().sum():,}")
        if readings_meters:
            print(f"  Overlap with readings_clean_hourly: {len(uniq_m & readings_meters):,} / {len(readings_meters):,}")

    if "feeder_id" in df.columns:
        f_clean = df["feeder_id"].astype("string").str.strip()
        print(f"  Unique feeder_id: {f_clean.nunique():,} -> {sorted(f_clean.dropna().unique().tolist())[:10]}")

    if "zone" in df.columns:
        z_clean = df["zone"].astype("string").str.strip()
        print(f"  Unique zone: {z_clean.nunique():,} -> {sorted(z_clean.dropna().unique().tolist())[:10]}")

    print("  Sample rows:")
    print(df.head(3).to_string(index=False))
    