"""Anomaly pipeline, brief Figure 8.

readings -> daily aggregates -> windowed features -> unlabelled detector per category (Isolation Forest)
                                                  -> labelled classifier (inspection outcomes)
         -> blend by rank -> top-k + reasons -> anomaly_scores -> API -> inspector outcome -> new labels

Leakage control: a labelled meter's features are computed from the WINDOW BEFORE its inspection date,
so the classifier never sees what happened after the inspector visited. Evaluation uses out-of-fold
predictions. Selection bias: labelled meters were chosen by the old process, so metrics on them are
not metrics on the whole population.
"""
import io
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score
from sklearn.model_selection import StratifiedKFold
from sklearn.preprocessing import StandardScaler

log = logging.getLogger("anomaly.pipeline")

WINDOW_DAYS = 60
FEATURES = ["mean_daily_kwh", "load_factor", "night_day_ratio", "zero_share", "zero_day_streak",
            "trend_ratio", "peer_z", "feeder_gap_change", "feeder_corr", "temp_sensitivity"]
MIN_PAIR_DAYS = 14          # fewest days a meter needs in the window for feeder_corr / temp_sensitivity
MIN_DAY_HOURS = 20          # a day with fewer readings than this is partial and is left out of both
READABLE = {
    "mean_daily_kwh": ("uses much less energy than similar meters", "uses much more energy than similar meters"),
    "load_factor": ("very peaky use (low load factor)", "unusually flat use (high load factor)"),
    "night_day_ratio": ("night use unusually low against day use", "night use unusually high against day use"),
    "zero_share": (None, "many hours read zero"),
    "zero_day_streak": (None, "long run of days reading zero"),
    "trend_ratio": ("use dropped sharply against the previous period", "use rose sharply against the previous period"),
    "peer_z": ("far below other meters of the same category", "far above other meters of the same category"),
    "feeder_gap_change": ("feeder losses fell", "feeder losses (feeder energy minus metered energy) rose"),
    "feeder_corr": ("daily use follows its feeder's load much less than similar meters do", None),
    "temp_sensitivity": ("use responds to temperature much less than similar meters", "use responds to temperature much more than similar meters"),
}
DAILY_SQL = """
SELECT r.meter_id, (r.ts_start AT TIME ZONE 'Asia/Kolkata')::date AS day,
       sum(r.kwh)::float8 AS kwh, max(r.kwh)::float8 AS peak, count(r.kwh)::int AS n,
       sum((r.kwh = 0)::int)::int AS zero_h,
       (sum(r.kwh) FILTER (WHERE extract(hour FROM r.ts_start AT TIME ZONE 'Asia/Kolkata') < 6))::float8 AS night,
       (sum(r.kwh) FILTER (WHERE extract(hour FROM r.ts_start AT TIME ZONE 'Asia/Kolkata') BETWEEN 10 AND 17))::float8 AS dayk
FROM meter_readings r WHERE r.kwh IS NOT NULL GROUP BY 1, 2"""
FEEDER_SQL = """
SELECT feeder_id, (ts_start AT TIME ZONE 'Asia/Kolkata')::date AS day, sum(load_kw)::float8 AS kwh
FROM clean_load WHERE load_kw IS NOT NULL GROUP BY 1, 2"""
METERS_SQL = "SELECT meter_id, feeder_id, category FROM meters"
FEEDERS_SQL = "SELECT feeder_id, zone FROM feeders"
WEATHER_SQL = """
SELECT zone, (ts_start AT TIME ZONE 'Asia/Kolkata')::date AS day, avg(temp_c)::float8 AS temp_c
FROM weather WHERE temp_c IS NOT NULL GROUP BY 1, 2"""
LABELS_SQL = "SELECT meter_id, inspected_on, outcome FROM inspection_labels WHERE outcome <> 'access_denied'"
# What the model reads from the cleaned tables, by name. The offline snapshot (app/offline/export.py) stores exactly
# these query results, so training from a snapshot and scoring from the database go through build() alike.
SOURCES = {"meter_daily": DAILY_SQL, "meters": METERS_SQL, "feeder_daily": FEEDER_SQL, "inspection_labels": LABELS_SQL,
           "feeders": FEEDERS_SQL, "weather_daily": WEATHER_SQL}
SORT_KEYS = {"meter_daily": ["meter_id", "day"], "meters": ["meter_id"], "feeder_daily": ["feeder_id", "day"],
             "inspection_labels": ["meter_id", "inspected_on", "outcome"], "feeders": ["feeder_id"],
             "weather_daily": ["zone", "day"]}


@dataclass
class Data:
    daily: pd.DataFrame        # meter_id, day, kwh, peak, n, zero_h, night, dayk
    meters: pd.DataFrame       # meter_id, feeder_id, category
    feeder_gap: pd.DataFrame   # feeder_id, day, gap (share of feeder energy not seen by these meters)
    labels: pd.DataFrame       # meter_id, inspected_on, y
    feeder_kwh: pd.DataFrame | None = None    # feeder_id, day, feeder_kwh (for feeder_corr); None = not available
    feeder_temp: pd.DataFrame | None = None   # feeder_id, day, temp_c, the feeder's zone temperature (temp_sensitivity)


def frames(conn) -> dict[str, pd.DataFrame]:
    """The query results the model is built from, one DataFrame per name in SOURCES."""
    return {name: pd.DataFrame(conn.execute(sql).fetchall()) for name, sql in SOURCES.items()}


def build(tables: dict[str, pd.DataFrame]) -> Data:
    """Data from the query results (database or snapshot). Rows are sorted first, so the order a source returns them
    in never changes a sum, and a snapshot gives the same features as the database it was taken from."""
    t = {name: df.sort_values(SORT_KEYS[name], kind="stable", ignore_index=True)
         if len(df) else df for name, df in tables.items()}
    daily, meters, fe, labels = t["meter_daily"], t["meters"], t["feeder_daily"], t["inspection_labels"].copy()
    daily["day"] = pd.to_datetime(daily["day"])
    fe["day"] = pd.to_datetime(fe["day"])
    metered = daily.merge(meters, on="meter_id").groupby(["feeder_id", "day"], as_index=False)["kwh"].sum()
    gap = fe.merge(metered, on=["feeder_id", "day"], suffixes=("_feeder", "_meters"))
    gap["gap"] = (gap["kwh_feeder"] - gap["kwh_meters"]) / gap["kwh_feeder"].where(gap["kwh_feeder"] > 0)
    if len(labels):
        labels["inspected_on"] = pd.to_datetime(labels["inspected_on"])
        labels["y"] = (labels["outcome"] == "confirmed").astype(int)
    # Older snapshots have only the first four tables: the two features that need the rest are then left at the
    # category median (features_at), so a snapshot taken before this change still builds.
    feeders, weather = t.get("feeders"), t.get("weather_daily")
    feeder_temp = None
    if feeders is not None and weather is not None and len(feeders) and len(weather):
        weather = weather.assign(day=pd.to_datetime(weather["day"]))
        feeder_temp = feeders[["feeder_id", "zone"]].merge(weather, on="zone")[["feeder_id", "day", "temp_c"]]
    return Data(daily, meters, gap[["feeder_id", "day", "gap"]], labels,
                fe[["feeder_id", "day", "kwh"]].rename(columns={"kwh": "feeder_kwh"}), feeder_temp)


def load(conn) -> Data:
    return build(frames(conn))


def robust_z(x: pd.Series) -> pd.Series:
    med = x.median()
    mad = (x - med).abs().median() * 1.4826
    return (x - med) / mad if mad > 0 else x * 0.0


def pair_stats(cur: pd.DataFrame, meters: pd.DataFrame, other: pd.DataFrame | None, col: str) -> pd.DataFrame:
    """Per meter, over the window's complete days, the daily kWh paired with `other[col]` (a feeder-level daily series):
    returns n, corr and slope (kWh per unit of col). NaN where fewer than MIN_PAIR_DAYS days pair up or `col` is flat."""
    cols = ["n", "corr", "slope"]
    if other is None or not len(other):
        return pd.DataFrame(columns=cols, dtype=float)
    p = (cur[cur.n >= MIN_DAY_HOURS][["meter_id", "day", "kwh"]].dropna()
         .merge(meters[["meter_id", "feeder_id"]], on="meter_id")
         .merge(other[["feeder_id", "day", col]].dropna(), on=["feeder_id", "day"]))
    if p.empty:
        return pd.DataFrame(columns=cols, dtype=float)
    p = p.assign(xx=p[col] ** 2, yy=p["kwh"] ** 2, xy=p[col] * p["kwh"])
    s = p.groupby("meter_id")[[col, "kwh", "xx", "yy", "xy"]].sum().join(p.groupby("meter_id").size().rename("n"))
    n = s["n"].astype(float)
    cov = s["xy"] / n - (s[col] / n) * (s["kwh"] / n)
    var_x = (s["xx"] / n - (s[col] / n) ** 2).clip(lower=0)
    var_y = (s["yy"] / n - (s["kwh"] / n) ** 2).clip(lower=0)
    ok = n >= MIN_PAIR_DAYS
    corr = (cov / np.sqrt(var_x * var_y)).where(ok & (var_x * var_y > 1e-12))
    slope = (cov / var_x).where(ok & (var_x > 1e-9))
    return pd.DataFrame({"n": n, "corr": corr, "slope": slope, "mean_kwh": s["kwh"] / n})


def features_at(d: Data, end: pd.Timestamp, window: int = WINDOW_DAYS) -> pd.DataFrame:
    """Features for every meter from the `window` days ending the day before `end` (nothing after it)."""
    start, prev = end - pd.Timedelta(days=window), end - pd.Timedelta(days=2 * window)
    cur = d.daily[(d.daily.day >= start) & (d.daily.day < end)]
    old = d.daily[(d.daily.day >= prev) & (d.daily.day < start)]
    g = cur.groupby("meter_id")
    f = pd.DataFrame({
        "mean_daily_kwh": g["kwh"].mean(),
        "load_factor": (g["kwh"].sum() / g["n"].sum()) / g["peak"].max().where(g["peak"].max() > 0),
        "night_day_ratio": g["night"].sum() / g["dayk"].sum().where(g["dayk"].sum() > 0),
        "zero_share": g["zero_h"].sum() / g["n"].sum(),
    })
    zero_days = cur.assign(z=cur.zero_h >= 20).sort_values("day")
    f["zero_day_streak"] = zero_days.groupby("meter_id")["z"].apply(
        lambda s: s.groupby((~s).cumsum()).sum().max()).astype(float)
    recent = cur[cur.day >= end - pd.Timedelta(days=30)].groupby("meter_id")["kwh"].mean()
    f["trend_ratio"] = recent / old.groupby("meter_id")["kwh"].mean().where(lambda s: s > 0)
    # Brief 8.2: meters on one feeder should move together (feeder_corr), and cooling or heating load should respond to
    # weather (temp_sensitivity). Both use daily totals over the window, not hourly series, so they need no new
    # hourly source. temp_sensitivity is the slope of daily kWh on the zone's daily mean temperature, as a share of the
    # meter's own mean daily kWh per degree, so a large and a small consumer are comparable.
    f["feeder_corr"] = pair_stats(cur, d.meters, d.feeder_kwh, "feeder_kwh")["corr"]
    ts = pair_stats(cur, d.meters, d.feeder_temp, "temp_c")
    f["temp_sensitivity"] = (ts["slope"] / ts["mean_kwh"].where(ts["mean_kwh"] > 0)) if len(ts) else np.nan
    f = f.join(d.meters.set_index("meter_id"), how="inner")
    f["peer_z"] = f.groupby("category")["mean_daily_kwh"].transform(robust_z)
    gc = d.feeder_gap[(d.feeder_gap.day >= start) & (d.feeder_gap.day < end)].groupby("feeder_id")["gap"].mean()
    gp = d.feeder_gap[(d.feeder_gap.day >= prev) & (d.feeder_gap.day < start)].groupby("feeder_id")["gap"].mean()
    f["feeder_gap_change"] = f["feeder_id"].map((gc - gp).fillna(0.0))
    f[FEATURES] = f[FEATURES].replace([np.inf, -np.inf], np.nan)
    f[FEATURES] = f.groupby("category")[FEATURES].transform(lambda c: c.fillna(c.median())).fillna(0.0)
    return f


def fit_unsupervised(pop: pd.DataFrame, seed: int = 7) -> dict:
    """Isolation Forest per category, fitted on the population: {category: (scaler, forest)}."""
    models = {}
    for cat, part in pop.groupby("category"):
        sc = StandardScaler().fit(part[FEATURES])
        models[cat] = (sc, IsolationForest(n_estimators=300, random_state=seed).fit(sc.transform(part[FEATURES])))
    return models


def apply_unsupervised(models: dict, rows: pd.DataFrame, features: list[str] | None = None) -> pd.Series:
    """Scores from fitted forests; higher = more unusual. A category the forests never saw stays NaN.
    `features` is the list the forests were fitted with (model["features"]); a model trained before a feature was
    added keeps scoring on its own list, so adding a feature never breaks the champion that is being served."""
    features = features or FEATURES
    out = pd.Series(index=rows.index, dtype=float)
    for cat, (sc, iso) in models.items():
        sel = rows["category"] == cat
        if sel.any():
            out[sel] = -iso.decision_function(sc.transform(rows.loc[sel, features]))
    return out


def unsupervised_scores(pop: pd.DataFrame, rows: pd.DataFrame | None = None, seed: int = 7) -> pd.Series:
    """Isolation Forest per category, fitted on the population; higher = more unusual."""
    return apply_unsupervised(fit_unsupervised(pop, seed), pop if rows is None else rows)


def baseline_scores(rows: pd.DataFrame) -> pd.Series:
    """The previous starter's rule, kept as the bar to beat."""
    return (-rows["peer_z"]).clip(lower=0) + 4 * rows["zero_share"] + rows["night_day_ratio"].clip(upper=5) * 0.0


def pct(s: pd.Series) -> pd.Series:
    return s.rank(pct=True)


def at_k(y: np.ndarray, score: np.ndarray, k: int) -> dict:
    order = np.argsort(-score)[:k]
    hits = int(y[order].sum())
    base = y.mean() if len(y) else 0
    return {"precision": hits / k, "recall": hits / max(int(y.sum()), 1),
            "lift": (hits / k) / base if base else None}


def labelled_rows(d: Data, pop_now: pd.DataFrame) -> pd.DataFrame:
    """Features for each labelled meter as of its inspection date (latest inspection per meter)."""
    rows = []
    # A label recorded after the newest reading (console feedback on today's list) is described by the newest
    # data there is, not by an empty window.
    data_end = pd.Timestamp(d.daily.day.max()) + pd.Timedelta(days=1)
    for end, part in d.labels.sort_values("inspected_on").groupby("inspected_on"):
        part = part.drop_duplicates("meter_id", keep="last")      # the same meter reported twice on one day
        f = features_at(d, min(pd.Timestamp(end), data_end))
        if f.empty:
            continue
        rows.append(f.loc[f.index.intersection(part["meter_id"])].assign(
            y=part.set_index("meter_id")["y"], inspected_on=end))
    if not rows:
        return pd.DataFrame(columns=[*FEATURES, "y", "inspected_on"])
    lab = pd.concat(rows)
    lab = lab[~lab.index.duplicated(keep="last")]
    return lab.dropna(subset=FEATURES)            # meters with no readings before their inspection


# Fixed, versioned holdout (brief Figure 6 gate): the meters inspected up to this date. Labels recorded later
# (console feedback) only ever join the training folds, so every nightly run is scored on the same meters.
HOLDOUT_CUTOFF = pd.Timestamp("2024-09-30")
HOLDOUT_VERSION = "anomaly-holdout-v1: labels inspected on or before 2024-09-30"


MODEL_KIND = "iforest_logreg_blend"
SETTINGS = {"unsupervised": "IsolationForest(300) per category", "supervised": "LogisticRegression(balanced, C=0.5)",
            "blend": "0.5 rank + 0.5 rank",
            "evaluation": "cross-fitted on the fixed holdout, features as of each inspection date"}


def fit(d: Data, seed: int = 7) -> dict:
    """Fit everything the blend needs from one Data, with fixed seeds. The only function here that trains: it runs
    offline (app/offline/train.py) or in an admin's retrain run, never in the score-only run. Returns the model:
      iforest        {category: (scaler, IsolationForest)} fitted on the population as of the newest day
      classifier     (scaler, LogisticRegression) fitted on every label, or None with fewer than 4 confirmed
      holdout_folds  per fold of the fixed holdout: its meters, their labels, and the classifier fitted WITHOUT them
                     (plus every label newer than the holdout), so evaluate() can score the holdout later, out of fold,
                     without fitting anything
    Leakage: a labelled meter's features come from the window before its inspection (labelled_rows)."""
    end = d.daily["day"].max() + pd.Timedelta(days=1)
    pop = features_at(d, end)
    model = {"kind": MODEL_KIND, "features": FEATURES, "window_days": WINDOW_DAYS, "seed": seed,
             "holdout_version": HOLDOUT_VERSION, "as_of": str(end.date()), "settings": SETTINGS,
             "iforest": fit_unsupervised(pop, seed), "classifier": None, "holdout_folds": [], "coefficients": None}
    if len(d.labels) and d.labels["y"].sum() >= 4:
        lab_all = labelled_rows(d, pop)
        in_hold = pd.to_datetime(lab_all["inspected_on"]) <= HOLDOUT_CUTOFF
        lab, extra = lab_all[in_hold], lab_all[~in_hold]
        X, y = lab[FEATURES].to_numpy(), lab["y"].to_numpy()
        Xe, ye = extra[FEATURES].to_numpy(), extra["y"].to_numpy()
        skf = StratifiedKFold(n_splits=min(5, int(y.sum())), shuffle=True, random_state=seed)
        for tr, te in skf.split(X, y):
            Xtr, ytr = np.vstack([X[tr], Xe]), np.concatenate([y[tr], ye])     # newer labels: training only
            sc = StandardScaler().fit(Xtr)
            clf = LogisticRegression(class_weight="balanced", C=0.5, max_iter=2000).fit(sc.transform(Xtr), ytr)
            model["holdout_folds"].append({"meters": lab.index[te].tolist(), "y": y[te].astype(int).tolist(),
                                           "scaler": sc, "classifier": clf})
        model["training_only_labels"] = len(extra)
        Xa, ya = lab_all[FEATURES].to_numpy(), lab_all["y"].to_numpy()          # final model: every label
        sc = StandardScaler().fit(Xa)
        clf = LogisticRegression(class_weight="balanced", C=0.5, max_iter=2000).fit(sc.transform(Xa), ya)
        model["classifier"] = (sc, clf)
        model["coefficients"] = dict(zip(FEATURES, np.round(clf.coef_[0], 4).tolist()))
    return model


def evaluate(model: dict, d: Data, k: int = 10) -> dict:
    """The gate's evidence on the fixed holdout, from a fitted model, fitting nothing: each holdout meter is scored by
    the fold classifier that never saw its label, and by the stored forests. Gives the same out-of-fold numbers as at
    training time when the data is the same. Raises ValueError when the holdout here (meters or outcomes) is not the
    one the model was fitted with, because the numbers would no longer be out of fold."""
    if not model["holdout_folds"]:
        return {}
    lab_all = labelled_rows(d, None)
    lab = lab_all[pd.to_datetime(lab_all["inspected_on"]) <= HOLDOUT_CUTOFF]
    fitted = {m: (i, yv) for i, f in enumerate(model["holdout_folds"]) for m, yv in zip(f["meters"], f["y"])}
    here = {m: int(yv) for m, yv in lab["y"].items()}
    if here != {m: yv for m, (_, yv) in fitted.items()}:
        raise ValueError(f"holdout mismatch: {len(here)} labelled meters here ({sum(here.values())} confirmed), "
                         f"{len(fitted)} when the model was fitted ({sum(v for _, v in fitted.values())} confirmed)")
    feats = model["features"]
    X, y = lab[feats].to_numpy(), lab["y"].to_numpy()
    fold = np.array([fitted[m][0] for m in lab.index])
    oof = np.zeros(len(lab))
    for i, f in enumerate(model["holdout_folds"]):
        oof[fold == i] = f["classifier"].predict_proba(f["scaler"].transform(X[fold == i]))[:, 1]
    u_lab = apply_unsupervised(model["iforest"], lab, feats).to_numpy()
    blend_lab = 0.5 * pd.Series(u_lab).rank(pct=True).to_numpy() + 0.5 * pd.Series(oof).rank(pct=True).to_numpy()
    base_lab = baseline_scores(lab).to_numpy()
    metrics = {}
    for name, s in {"baseline": base_lab, "unsupervised": u_lab, "supervised": oof, "blend": blend_lab}.items():
        m = at_k(y, s, k)
        metrics.update({f"{name}_precision_at_{k}": m["precision"], f"{name}_recall_at_{k}": m["recall"],
                        f"{name}_lift_at_{k}": m["lift"], f"{name}_pr_auc": average_precision_score(y, s)})
    metrics.update({"labelled_meters": len(lab), "labelled_positives": int(y.sum()),
                    "training_only_labels": model.get("training_only_labels", 0)})
    return metrics


def score(model: dict, d: Data, top_reasons: int = 3) -> dict:
    """Rank every meter with a fitted model, fitting nothing: features as of the newest day, the stored forests and
    classifier, blended by rank."""
    end = d.daily["day"].max() + pd.Timedelta(days=1)
    pop = features_at(d, end)
    feats = model["features"]
    unsup = apply_unsupervised(model["iforest"], pop, feats)
    sup = pd.Series(0.5, index=pop.index)
    if model["classifier"] is not None:
        sc, clf = model["classifier"]
        sup = pd.Series(clf.predict_proba(sc.transform(pop[feats].to_numpy()))[:, 1], index=pop.index)
    s = 0.5 * pct(unsup) + 0.5 * pct(sup)
    return {"rows": ranked_rows(pop, s, top_reasons), "as_of": str(end.date()), "features": model["features"],
            "n_meters": len(pop), "window_days": model["window_days"]}


def run(conn, top_reasons: int = 3, seed: int = 7) -> dict:
    """Fit, evaluate on the fixed holdout and score in one go (an admin's retrain run in the stack)."""
    d = load(conn)
    model = fit(d, seed)
    metrics = evaluate(model, d)
    if model["coefficients"]:
        metrics["coefficients"] = model["coefficients"]
    return {**score(model, d, top_reasons), "metrics": metrics, "model": model}


def dump_model(model: dict) -> bytes:
    """The fitted model as compressed joblib bytes (model.joblib)."""
    buf = io.BytesIO()
    joblib.dump(model, buf, compress=3)
    return buf.getvalue()


def load_model(data: bytes) -> dict:
    """Unpickle a model.joblib. Unpickling runs code: load only artifacts this project wrote, after checking their
    sha256 and the scikit-learn version they were written with (app/offline/import_model.py does both)."""
    model = joblib.load(io.BytesIO(data))
    if not isinstance(model, dict) or model.get("kind") != MODEL_KIND:
        raise ValueError("not an anomaly blend model: expected a dict with kind " + MODEL_KIND)
    return model


def ranked_rows(pop: pd.DataFrame, score: pd.Series, top_reasons: int = 3) -> list[dict]:
    """Rank meters by score and explain each with its largest deviations from its category's peers."""
    z = pop.groupby("category")[FEATURES].transform(robust_z)
    ranked = score.sort_values(ascending=False, kind="stable")
    out_rows = []
    for rank, (meter, s) in enumerate(ranked.items(), 1):
        reasons = []
        for feat, val in z.loc[meter].abs().sort_values(ascending=False).items():
            if val < 2 or len(reasons) >= top_reasons:
                break
            text = READABLE[feat][0 if z.loc[meter, feat] < 0 else 1]
            if text:
                zv = z.loc[meter, feat]
                size = f"{zv:+.1f} robust SD" if abs(zv) < 10 else ("over 10 robust SD" if zv > 0 else "below -10 robust SD")
                reasons.append(f"{text} ({size})")
        out_rows.append({"meter_id": meter, "score": round(float(s), 4), "rank": rank, "reasons": reasons})
    return out_rows


# Stand-in champion that needs no training. Models are trained offline and imported; until one is, the nightly
# score-only run registers this rule as champion when the registry has none. It is baseline_scores(): distance below
# the meter's category peers plus the share of hours reading zero. Nothing is fitted.
STANDIN_KIND = "peer_distance_rule"
STANDIN_FEATURES = ["peer_z", "zero_share"]


def run_standin(conn, top_reasons: int = 3, k: int = 10) -> dict:
    """Score every meter with the peer-distance rule, and evaluate the rule on the fixed holdout labels (features as of
    each inspection date, as for the trained model) so the gate has a champion number to compare with."""
    d = load(conn)
    end = d.daily["day"].max() + pd.Timedelta(days=1)
    pop = features_at(d, end)
    metrics: dict = {}
    if len(d.labels) and d.labels["y"].sum() >= 1:
        lab_all = labelled_rows(d, pop)
        lab = lab_all[pd.to_datetime(lab_all["inspected_on"]) <= HOLDOUT_CUTOFF]
        y, s = lab["y"].to_numpy().astype(int), baseline_scores(lab).to_numpy()
        if y.sum():
            m = at_k(y, s, k)
            metrics = {f"standin_precision_at_{k}": m["precision"], f"standin_recall_at_{k}": m["recall"],
                       f"standin_lift_at_{k}": m["lift"], "standin_pr_auc": average_precision_score(y, s),
                       "labelled_meters": len(lab), "labelled_positives": int(y.sum())}
    score = pct(baseline_scores(pop))
    return {"rows": ranked_rows(pop, score, top_reasons), "metrics": metrics, "as_of": str(end.date()),
            "features": STANDIN_FEATURES, "n_meters": len(pop), "window_days": WINDOW_DAYS}


def save(conn, result: dict, model_version: str) -> str:
    run_id = f"AN-{datetime.now(timezone.utc):%Y%m%d%H%M}-{uuid.uuid4().hex[:4]}"
    with conn.cursor() as cur:
        cur.executemany("INSERT INTO anomaly_scores (run_id, meter_id, score, rank, reasons, model_version) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        [(run_id, r["meter_id"], r["score"], r["rank"], json.dumps(r["reasons"]), model_version)
                         for r in result["rows"]])
    return run_id


def sanity(result: dict, n_meters: int) -> dict:
    """Release checks the gate requires: correct shape, no missing or out-of-range values, a usable ranking."""
    rows = result["rows"]
    scores = np.array([r["score"] for r in rows], dtype=float)
    ranks = [r["rank"] for r in rows]
    checks = {
        "one_row_per_meter": len(rows) == n_meters and len({r["meter_id"] for r in rows}) == len(rows),
        "scores_finite_0_1": bool(len(scores)) and bool(np.all(np.isfinite(scores)) and scores.min() >= 0 and scores.max() <= 1),
        "ranks_1_to_n": ranks == list(range(1, len(rows) + 1)),
        "not_constant": bool(len(scores)) and float(np.ptp(scores)) > 0,
    }
    return {"passed": all(checks.values()), "checks": checks}
