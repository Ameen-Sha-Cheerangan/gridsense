import numpy as np
import pandas as pd

from app.model.pipeline import FEATURES, Data, at_k, features_at, unsupervised_scores


def synthetic(days=150, meters=30):
    rng = np.random.default_rng(0)
    rows = []
    for m in range(meters):
        for d in range(days):
            kwh = 8 + rng.normal(0, 0.5)
            if m == 0 and d > days - 40:          # meter 0: supply bypassed, reads zero
                kwh = 0.0
            rows.append({"meter_id": f"M{m:06d}", "day": pd.Timestamp("2024-01-01") + pd.Timedelta(days=d),
                         "kwh": kwh, "peak": kwh / 10, "n": 24, "zero_h": 24 if kwh == 0 else 0,
                         "night": kwh * 0.2, "dayk": kwh * 0.4})
    daily = pd.DataFrame(rows)
    meters_df = pd.DataFrame({"meter_id": [f"M{m:06d}" for m in range(meters)], "feeder_id": "F01",
                              "category": "household"})
    gap = pd.DataFrame({"feeder_id": "F01", "day": daily.day.unique(), "gap": 0.1})
    return Data(daily, meters_df, gap, pd.DataFrame())


def test_features_use_only_the_window_before_end():
    d = synthetic()
    end = pd.Timestamp("2024-03-01")
    f = features_at(d, end)
    assert set(FEATURES) <= set(f.columns) and not f[FEATURES].isna().any().any()
    assert f.loc["M000000", "zero_share"] == 0          # the zeros start after `end`


def test_zero_meter_is_most_unusual():
    d = synthetic()
    f = features_at(d, d.daily.day.max() + pd.Timedelta(days=1))
    assert f.loc["M000000", "zero_day_streak"] >= 30
    assert unsupervised_scores(f).idxmax() == "M000000"


def test_at_k():
    m = at_k(np.array([1, 0, 1, 0]), np.array([0.9, 0.8, 0.7, 0.1]), 2)
    assert m["precision"] == 0.5 and m["recall"] == 0.5 and m["lift"] == 1.0


def test_label_recorded_after_the_data_still_counts():
    """Console feedback today on meters whose readings end earlier: described by the newest data, not dropped."""
    from app.model.pipeline import labelled_rows
    d = synthetic()
    labels = pd.DataFrame({"meter_id": ["M000000", "M000000", "M000001"], "y": [1, 1, 0],
                           "inspected_on": [pd.Timestamp("2026-12-04")] * 2 + [pd.Timestamp("2024-03-01")]})
    d = Data(d.daily, d.meters, d.feeder_gap, labels)
    lab = labelled_rows(d, None)
    assert set(lab.index) == {"M000000", "M000001"}
    assert lab.loc["M000000", "zero_day_streak"] >= 30
