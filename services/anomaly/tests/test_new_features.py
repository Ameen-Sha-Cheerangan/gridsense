"""feeder_corr and temp_sensitivity (brief 8.2), and the guarantee that adding a feature never breaks an older model."""
import numpy as np
import pandas as pd

from app.model import pipeline
from app.model.pipeline import FEATURES, Data, features_at, pair_stats

DAYS = 120
START = pd.Timestamp("2024-01-01")
OLD_FEATURES = ["mean_daily_kwh", "load_factor", "night_day_ratio", "zero_share", "zero_day_streak",
                "trend_ratio", "peer_z", "feeder_gap_change"]


def world(kind=None, meters=12, seed=1):
    """One feeder, one zone. Meter M000000 is the one under test; the rest follow the feeder and the weather."""
    rng = np.random.default_rng(seed)
    days = pd.date_range(START, periods=DAYS)
    temp = 28 + 6 * np.sin(np.arange(DAYS) / 9) + rng.normal(0, 0.5, DAYS)         # the zone's daily mean, deg C
    demand = 100 + 20 * np.sin(np.arange(DAYS) / 5) + rng.normal(0, 3, DAYS)        # the feeder's shared daily pattern
    rows = []
    for m in range(meters):
        for i, day in enumerate(days):
            kwh = 8 + 0.04 * (demand[i] - 100) + 0.3 * (temp[i] - 28) + rng.normal(0, 0.1)
            if m == 0 and kind == "unrelated":
                kwh = 8 + rng.normal(0, 1.5)                                         # ignores feeder and weather
            if m == 0 and kind == "flat":
                kwh = 8 + rng.normal(0, 0.05)
            rows.append({"meter_id": f"M{m:06d}", "day": day, "kwh": kwh, "peak": kwh / 10, "n": 24,
                         "zero_h": 0, "night": kwh * 0.2, "dayk": kwh * 0.4})
    daily = pd.DataFrame(rows)
    meters_df = pd.DataFrame({"meter_id": [f"M{m:06d}" for m in range(meters)], "feeder_id": "F01",
                              "category": "household"})
    gap = pd.DataFrame({"feeder_id": "F01", "day": days, "gap": 0.1})
    # The feeder carries what its meters use, plus 10 % that is not metered, so it follows the weather too.
    feeder = pd.DataFrame({"feeder_id": "F01", "day": days,
                           "feeder_kwh": (daily.groupby("day")["kwh"].sum() / 0.9).reindex(days).to_numpy()})
    ftemp = pd.DataFrame({"feeder_id": "F01", "day": days, "temp_c": temp})
    return Data(daily, meters_df, gap, pd.DataFrame(), feeder, ftemp)


def test_a_meter_that_ignores_the_feeder_has_low_feeder_corr():
    d = world("unrelated")
    f = features_at(d, START + pd.Timedelta(days=DAYS))
    assert f.loc["M000001", "feeder_corr"] > 0.8
    assert abs(f.loc["M000000", "feeder_corr"]) < 0.5


def test_temp_sensitivity_is_the_share_of_use_per_degree():
    d = world()
    f = features_at(d, START + pd.Timedelta(days=DAYS))
    # kwh = 8 + 0.3 * (temp - 28) + the feeder term: about 0.3 / 8 = 3.75 % of mean use per degree
    assert 0.02 < f.loc["M000001", "temp_sensitivity"] < 0.06


def test_a_meter_that_ignores_the_weather_has_low_temp_sensitivity():
    d = world("flat")
    f = features_at(d, START + pd.Timedelta(days=DAYS))
    assert abs(f.loc["M000000", "temp_sensitivity"]) < 0.01 < f.loc["M000001", "temp_sensitivity"]


def test_the_window_ends_before_end():
    """Readings after `end` must not move the new features (no leakage)."""
    d = world()
    end = START + pd.Timedelta(days=90)
    a = features_at(d, end)
    later = d.daily.copy()
    later.loc[later.day >= end, "kwh"] = 1000.0
    b = features_at(Data(later, d.meters, d.feeder_gap, d.labels, d.feeder_kwh, d.feeder_temp), end)
    pd.testing.assert_frame_equal(a[["feeder_corr", "temp_sensitivity"]], b[["feeder_corr", "temp_sensitivity"]])


def test_too_few_days_gives_nan_in_pair_stats_and_the_median_in_features():
    d = world()
    end = START + pd.Timedelta(days=DAYS)
    short = d.daily[(d.daily.meter_id != "M000000") | (d.daily.day >= end - pd.Timedelta(days=10))]
    ps = pair_stats(short[short.day >= end - pd.Timedelta(days=60)], d.meters, d.feeder_kwh, "feeder_kwh")
    assert np.isnan(ps.loc["M000000", "corr"])
    f = features_at(Data(short, d.meters, d.feeder_gap, d.labels, d.feeder_kwh, d.feeder_temp), end)
    assert not f[FEATURES].isna().any().any()
    assert np.isclose(f.loc["M000000", "feeder_corr"], f["feeder_corr"].drop("M000000").median())


def test_partial_days_are_left_out():
    d = world()
    end = START + pd.Timedelta(days=DAYS)
    cur = d.daily[d.daily.day >= end - pd.Timedelta(days=60)]
    partial = cur.assign(n=np.where(cur.day < end - pd.Timedelta(days=50), 5, cur.n))
    full, cut = pair_stats(cur, d.meters, d.feeder_kwh, "feeder_kwh"), pair_stats(partial, d.meters, d.feeder_kwh, "feeder_kwh")
    assert (cut["n"] == full["n"] - 10).all()


def test_missing_feeder_or_weather_tables_do_not_break_features():
    """An older snapshot has no feeders or weather: both features fall back to 0, everything else is unchanged."""
    d = world()
    d = Data(d.daily, d.meters, d.feeder_gap, d.labels)             # feeder_kwh and feeder_temp left as None
    f = features_at(d, START + pd.Timedelta(days=DAYS))
    assert not f[FEATURES].isna().any().any()
    assert (f["feeder_corr"] == 0).all() and (f["temp_sensitivity"] == 0).all()


def test_build_joins_zone_temperature_to_feeders():
    t = {"meter_daily": world().daily.assign(day=lambda x: x.day.dt.date),
         "meters": world().meters,
         "feeder_daily": world().feeder_kwh.rename(columns={"feeder_kwh": "kwh"}).assign(day=lambda x: x.day.dt.date),
         "inspection_labels": pd.DataFrame({"meter_id": ["M000000"], "inspected_on": [START.date()],
                                            "outcome": ["confirmed"]}),
         "feeders": pd.DataFrame({"feeder_id": ["F01"], "zone": ["Z1"]}),
         "weather_daily": pd.DataFrame({"zone": "Z1", "day": [(START + pd.Timedelta(days=i)).date() for i in range(DAYS)],
                                        "temp_c": 30.0})}
    d = pipeline.build(t)
    assert list(d.feeder_temp.columns) == ["feeder_id", "day", "temp_c"] and len(d.feeder_temp) == DAYS
    assert len(d.feeder_kwh) == DAYS
    old = pipeline.build({k: v for k, v in t.items() if k not in ("feeders", "weather_daily")})
    assert old.feeder_temp is None


def test_a_model_trained_before_the_new_features_still_scores_and_evaluates():
    """The champion in the registry was fitted on OLD_FEATURES. After this change it must keep working until a new
    model is imported and passes the gate."""
    d = world("unrelated")
    labels = pd.DataFrame({"meter_id": [f"M{m:06d}" for m in range(8)],
                           "inspected_on": [START + pd.Timedelta(days=100)] * 8,
                           "y": [1, 1, 1, 1, 0, 0, 0, 0]})
    d = Data(d.daily, d.meters, d.feeder_gap, labels, d.feeder_kwh, d.feeder_temp)
    saved = pipeline.FEATURES
    try:
        pipeline.FEATURES = OLD_FEATURES
        old_model = pipeline.fit(d, seed=7)
    finally:
        pipeline.FEATURES = saved
    assert old_model["features"] == OLD_FEATURES and pipeline.FEATURES != OLD_FEATURES
    r = pipeline.score(old_model, d)
    assert r["features"] == OLD_FEATURES and pipeline.sanity(r, r["n_meters"])["passed"]
    pipeline.evaluate(old_model, d)                                # must not raise a feature-count error
    new_model = pipeline.fit(d, seed=7)
    assert new_model["features"] == FEATURES and len(FEATURES) == len(OLD_FEATURES) + 2
