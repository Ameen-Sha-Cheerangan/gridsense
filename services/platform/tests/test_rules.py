import pandas as pd

from pipeline import rules
from pipeline.rules import Quarantine


def test_parse_ts_handles_all_four_formats():
    s = pd.Series(["2024-01-01T05:30:00+05:30", "2024-01-01T00:00:00Z", "01/01/2024 05:30", "2024-01-01 05:30", "junk"])
    out = rules.parse_ts(s)
    expected = pd.Timestamp("2024-01-01T00:00:00Z")
    assert (out.iloc[:4] == expected).all()
    assert pd.isna(out.iloc[4])


def test_dayfirst_is_day_then_month():
    out = rules.parse_ts(pd.Series(["13/03/2024 00:00"]))
    assert out.iloc[0] == pd.Timestamp("2024-03-12T18:30:00Z")  # 13 March 00:00 IST


def test_meter_ids_are_normalised():
    assert rules.normalise_meter_id(pd.Series(["m000219", "M000034 "])).tolist() == ["M000219", "M000034"]


def test_off_hour_reading_snaps_and_loses_to_on_hour_reading():
    ts = rules.parse_ts(pd.Series(["2024-03-06T16:00:00+05:30", "2024-03-06T16:45:00+05:30", "2024-03-06T18:15:00+05:30"]))
    snapped, moved = rules.snap_to_local_hour(ts)
    df = pd.DataFrame({"meter_id": "M1", "ts_start": snapped, "kwh": [1.0, 9.0, 2.0], "_snapped": moved})
    kept, n = rules.prefer_on_hour(df, ["meter_id", "ts_start"])
    assert n == 1
    assert sorted(kept["kwh"]) == [1.0, 2.0]  # 16:00 kept over 16:45; 18:15 had no rival so it moved to 18:00


def test_short_gap_interpolated_long_gap_left_empty():
    hours = pd.date_range("2024-01-01", periods=10, freq="h", tz="UTC")
    keep = [0, 1, 3, 4, 8, 9]  # gap of 1 hour (2) and gap of 3 hours (5, 6, 7)
    df = pd.DataFrame({"meter_id": "M1", "ts_start": hours[keep], "kwh": [1.0, 2.0, 4.0, 5.0, 9.0, 10.0],
                       "is_estimated": False})
    out = rules.fill_short_gaps(df, "meter_id", ["kwh"])
    assert len(out) == 7                      # one hour filled, three left missing
    filled = out[out["is_estimated"]]
    assert filled["kwh"].tolist() == [3.0]
    assert not out["ts_start"].isin(hours[[5, 6, 7]]).any()


def test_quarantine_keeps_reason_and_raw_line():
    df = pd.DataFrame({"kwh": [1.0, -2.0], "_row": [2, 3], "_raw": ["M1,1", "M1,-2"]})
    q = Quarantine()
    rest = q.add(df, df["kwh"] < 0, "negative_energy", "x.csv")
    assert len(rest) == 1
    row = q.frame().iloc[0]
    assert (row["reason"], row["raw_row"], row["row_number"]) == ("negative_energy", "M1,-2", 3)
