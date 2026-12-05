"""Validation and cleaning rules. Pure pandas functions: no database, no file I/O.

Every rule either repairs a value (and says so) or moves the row to quarantine with a reason.
Nothing is dropped silently. Thresholds are module constants so the decision record can cite them.
"""
from __future__ import annotations

import pandas as pd

IST = "Asia/Kolkata"

# Thresholds (see docs/decisions/0001-cleaning-rules.md)
MAX_GAP_FILL_HOURS = 2          # gaps of 1-2 hours are interpolated, longer gaps stay empty
METER_MAX_SANCTIONED_RATIO = 3  # kWh in one hour above 3 x sanctioned kW is impossible
FEEDER_MAX_RATED_RATIO = 2.5    # load above 2.5 x rated kW is a sensor spike
TEMP_RANGE_C = (-10.0, 50.0)
HUMIDITY_RANGE = (0.0, 100.0)


def parse_ts(raw: pd.Series) -> pd.Series:
    """Parse the four timestamp styles found in the raw files and return UTC.

    - 2024-01-01T00:00:00+05:30  explicit offset
    - 2022-12-31T18:30:00Z       explicit UTC
    - 01/03/2024 00:00           day-first, no zone: local IST (verified from daily load shape)
    - 2023-01-01 00:00           no zone: local IST (weather; temperature peaks at 14:00)
    Unparseable values come back as NaT.
    """
    s = raw.astype("string").str.strip()
    has_zone = s.str.contains(r"(?:Z|[+-]\d\d:\d\d)$", regex=True, na=False)
    dayfirst = s.str.match(r"^\d\d/\d\d/\d{4} \d\d:\d\d$", na=False)
    naive = ~has_zone & ~dayfirst

    def local(values: pd.Series, fmt: str) -> pd.Series:
        t = pd.to_datetime(values, format=fmt, errors="coerce")
        return t.dt.tz_localize(IST, nonexistent="NaT", ambiguous="NaT").dt.tz_convert("UTC")

    parts = [
        pd.to_datetime(s[has_zone], utc=True, errors="coerce", format="ISO8601"),
        local(s[dayfirst], "%d/%m/%Y %H:%M"),
        local(s[naive], "ISO8601"),
    ]
    parts = [p.astype("datetime64[us, UTC]") for p in parts if len(p)]
    if not parts:
        return pd.Series(pd.NaT, index=s.index, dtype="datetime64[us, UTC]")
    return pd.concat(parts).reindex(s.index)


def on_local_hour(ts_utc: pd.Series) -> pd.Series:
    """True where the timestamp is the start of an hour in IST (the source systems' hour grid)."""
    local = ts_utc.dt.tz_convert(IST)
    return (local.dt.minute == 0) & (local.dt.second == 0)


def snap_to_local_hour(ts_utc: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Readings logged at :15, :30 or :45 belong to the hour they fall in. Floor them to that hour.

    Returns the snapped timestamps and a mask of the rows that moved. When an on-the-hour reading
    exists for the same hour, prefer_on_hour() keeps that one instead.
    """
    snapped = ts_utc.dt.tz_convert(IST).dt.floor("h").dt.tz_convert("UTC")
    return snapped, ~on_local_hour(ts_utc)


def prefer_on_hour(df: pd.DataFrame, keys: list[str], moved: str = "_snapped") -> tuple[pd.DataFrame, int]:
    """Dedupe on keys. A row that was snapped loses to an on-the-hour row; otherwise the latest row wins."""
    ordered = df.sort_values(moved, ascending=False, kind="stable")  # snapped rows first
    return dedupe_keep_latest(ordered, keys)


def normalise_meter_id(raw: pd.Series) -> pd.Series:
    """'m000219' and 'M000034 ' are the same meters as 'M000219' and 'M000034'."""
    return raw.astype("string").str.strip().str.upper()


class Quarantine:
    """Collects rejected rows with a reason, for the quarantine_rows table."""

    def __init__(self) -> None:
        self.parts: list[pd.DataFrame] = []

    def add(self, df: pd.DataFrame, mask: pd.Series, reason: str, source_file: str) -> pd.DataFrame:
        """Move rows where mask is True into quarantine, return the rest."""
        mask = mask.fillna(False).astype(bool)
        bad = df[mask]
        if len(bad):
            self.parts.append(pd.DataFrame({
                "source_file": source_file,
                "row_number": bad["_row"].astype("int64"),
                "reason": reason,
                "raw_row": bad["_raw"],
            }))
        return df[~mask]

    def frame(self) -> pd.DataFrame:
        cols = ["source_file", "row_number", "reason", "raw_row"]
        return pd.concat(self.parts, ignore_index=True) if self.parts else pd.DataFrame(columns=cols)

    def counts(self) -> dict[str, int]:
        f = self.frame()
        return {} if f.empty else {f"{k[0]}: {k[1]}": int(v) for k, v in
                                   f.groupby(["source_file", "reason"]).size().items()}


def dedupe_keep_latest(df: pd.DataFrame, keys: list[str]) -> tuple[pd.DataFrame, int]:
    """Same key twice: keep the row that appears latest in the export, report how many were removed."""
    dup = df.duplicated(keys, keep="last")
    return df[~dup], int(dup.sum())


def fill_short_gaps(df: pd.DataFrame, key: str, value_cols: list[str]) -> pd.DataFrame:
    """Put each series on a complete hourly grid and interpolate gaps of up to MAX_GAP_FILL_HOURS.

    Interpolated hours get is_estimated = True. Longer gaps stay missing (a gap is not a zero),
    so those hours are not written at all.
    """
    out = []
    for k, g in df.groupby(key, sort=False):
        g = g.set_index("ts_start").sort_index()
        grid = pd.date_range(g.index.min(), g.index.max(), freq="h", tz="UTC")
        g = g.reindex(grid)
        missing = g[value_cols[0]].isna()
        for c in value_cols:
            g[c] = g[c].interpolate(method="time", limit=MAX_GAP_FILL_HOURS, limit_area="inside")
            # interpolate fills the first `limit` hours of a long gap too: undo that
        run_id = missing.ne(missing.shift()).cumsum()
        run_len = missing.groupby(run_id).transform("sum")
        long_gap = missing & (run_len > MAX_GAP_FILL_HOURS)
        g.loc[long_gap, value_cols] = float("nan")
        g["is_estimated"] = g["is_estimated"].astype("boolean").fillna(False) | (missing & ~long_gap)
        g = g.dropna(subset=value_cols)
        g[key] = k
        out.append(g.rename_axis("ts_start").reset_index())
    return pd.concat(out, ignore_index=True) if out else df


def gap_stats(before: pd.DataFrame, after: pd.DataFrame) -> dict[str, int]:
    est_before = int(before["is_estimated"].sum()) if "is_estimated" in before else 0
    return {"rows_interpolated": int(after["is_estimated"].sum()) - est_before}
