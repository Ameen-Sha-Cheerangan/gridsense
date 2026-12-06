"""Regularised linear forecaster: the second baseline in brief Figure 9 ("regularised linear model on lag
features"). One global model for all feeders; the LSTM/GRU must beat this and seasonal naive.

Inputs at target hour t (all known 24 hours ahead, so one model serves horizons 1..24):
  load at t-24, t-48, t-168, t-336 and the mean of the same hour over the last 7 days (scaled per feeder),
  temperature at t-24 (yesterday's actual, never t's: using t's actual weather is leakage),
  hour of day as sin/cos (IST), weekday, holiday, feeder.
"""
import numpy as np
import pandas as pd

LAGS = [24, 48, 168, 336]
IST = "Asia/Kolkata"


def frame(load: pd.DataFrame, weather: pd.DataFrame, holidays: set, feeders: pd.DataFrame) -> pd.DataFrame:
    """Hourly grid per feeder with every input column. load: feeder_id, ts_start, load_kw."""
    out = []
    zone = feeders.set_index("feeder_id")["zone"]
    w = weather.set_index(["zone", "ts_start"])["temp_c"]
    for f, part in load.groupby("feeder_id"):
        s = part.set_index("ts_start")["load_kw"].sort_index()
        idx = pd.date_range(s.index.min(), s.index.max() + pd.Timedelta(hours=24), freq="h")
        s = s.reindex(idx)
        df = pd.DataFrame({"feeder_id": f, "ts": idx, "y": s.values})
        for lag in LAGS:
            df[f"lag{lag}"] = s.shift(lag).values
        df["same_hour_mean7"] = pd.concat([s.shift(24 * k) for k in range(1, 8)], axis=1).mean(axis=1).values
        temps = w.xs(zone[f], level="zone") if zone[f] in w.index.get_level_values(0) else pd.Series(dtype=float)
        df["temp_lag24"] = temps.reindex(idx - pd.Timedelta(hours=24)).values
        out.append(df)
    df = pd.concat(out, ignore_index=True)
    local = df["ts"].dt.tz_convert(IST)
    df["hour_sin"] = np.sin(2 * np.pi * local.dt.hour / 24)
    df["hour_cos"] = np.cos(2 * np.pi * local.dt.hour / 24)
    df["weekday"] = local.dt.weekday
    df["holiday"] = local.dt.date.isin(holidays).astype(float)
    return df


def future_rows(df: pd.DataFrame) -> pd.DataFrame:
    """The 24 hours after EACH feeder's own last actual. Cutting at the newest actual across all feeders would drop
    the first hours of a feeder whose data is a little behind."""
    last = df.dropna(subset=["y"]).groupby("feeder_id")["ts"].max()
    return df[df["ts"] > df["feeder_id"].map(last)]


def design(df: pd.DataFrame, model: dict) -> np.ndarray:
    """Model matrix. Load columns are divided by the feeder's scale so one model fits all feeders."""
    scale = df["feeder_id"].map(model["scale"]).to_numpy()
    cols = [df[c].to_numpy() / scale for c in [f"lag{h}" for h in LAGS] + ["same_hour_mean7"]]
    temp = (df["temp_lag24"].fillna(model["temp_mean"]).to_numpy() - model["temp_mean"]) / model["temp_std"]
    cols += [temp, df["hour_sin"].to_numpy(), df["hour_cos"].to_numpy(), df["holiday"].to_numpy()]
    cols += [(df["weekday"] == d).to_numpy(float) for d in range(1, 7)]
    cols += [(df["feeder_id"] == f).to_numpy(float) for f in model["feeders"][1:]]
    return np.column_stack([np.ones(len(df))] + cols)


def fit(df: pd.DataFrame, alpha: float = 1.0) -> dict:
    train = df.dropna(subset=["y", "same_hour_mean7"] + [f"lag{h}" for h in LAGS])
    feeders = sorted(train["feeder_id"].unique())
    model = {"kind": "ridge", "alpha": alpha, "lags": LAGS, "feeders": feeders,
             "scale": train.groupby("feeder_id")["y"].mean().to_dict(),
             "temp_mean": float(train["temp_lag24"].mean()), "temp_std": float(train["temp_lag24"].std() or 1.0)}
    X = design(train, model)
    y = train["y"].to_numpy() / train["feeder_id"].map(model["scale"]).to_numpy()
    reg = alpha * np.eye(X.shape[1])
    reg[0, 0] = 0.0                                              # do not shrink the intercept
    model["coef"] = np.linalg.solve(X.T @ X + reg, X.T @ y).tolist()
    model["train_rows"] = int(len(train))
    model["train_end"] = str(train["ts"].max())
    return model


def predict(df: pd.DataFrame, model: dict) -> np.ndarray:
    if model.get("kind") == "seasonal_naive_7d":              # the stand-in champion: no coefficients
        from app.model import standin
        return standin.predict(df)
    ok = df[[f"lag{h}" for h in LAGS] + ["same_hour_mean7"]].notna().all(axis=1).to_numpy()
    out = np.full(len(df), np.nan)
    if ok.any():
        sub = df[ok]
        out[ok] = design(sub, model) @ np.array(model["coef"]) * sub["feeder_id"].map(model["scale"]).to_numpy()
    return np.clip(out, 0, None)


def wape(y, p) -> float | None:
    m = ~(np.isnan(y) | np.isnan(p))
    d = np.abs(y[m]).sum()
    return float(np.abs(y[m] - p[m]).sum() / d) if d else None


def rmse(y, p) -> float | None:
    m = ~(np.isnan(y) | np.isnan(p))
    return float(np.sqrt(((y[m] - p[m]) ** 2).mean())) if m.any() else None


def rolling_origin(df: pd.DataFrame, origins: int = 4, days: int = 7, alpha: float = 1.0,
                   last: pd.Timestamp | None = None) -> dict:
    """Refit at each weekly origin on everything before it; score the next `days` days. Returns metrics
    for the model and both baselines, plus per-feeder-day errors for the forecast_errors table.
    `last` pins the end of the evaluation window (the versioned holdout); default = newest actual."""
    newest = df.dropna(subset=["y"])["ts"].max()
    last = newest if last is None else min(pd.Timestamp(last), newest)
    results, errors = {"ridge": [], "seasonal_naive_7d": [], "same_hour_yesterday": []}, []
    for i in range(origins, 0, -1):
        start = last - pd.Timedelta(days=days * i) + pd.Timedelta(hours=1)
        end = start + pd.Timedelta(days=days)
        model = fit(df[df["ts"] < start], alpha)
        test = df[(df["ts"] >= start) & (df["ts"] < end)].dropna(subset=["y"]).copy()
        test["ridge"] = predict(test, model)
        test["seasonal_naive_7d"] = test["lag168"]
        test["same_hour_yesterday"] = test["lag24"]
        for k in results:
            results[k].append(test[["y", k]].rename(columns={k: "p"}))
        test["day"] = test["ts"].dt.tz_convert(IST).dt.date
        for (f, day), g in test.groupby(["feeder_id", "day"]):
            for k in ("ridge", "seasonal_naive_7d"):
                errors.append({"feeder_id": f, "day": day, "model": k,
                               "wape": wape(g["y"].to_numpy(), g[k].to_numpy()),
                               "rmse": rmse(g["y"].to_numpy(), g[k].to_numpy())})
    metrics = {}
    for k, parts in results.items():
        allp = pd.concat(parts)
        metrics[f"{k}_wape"] = wape(allp["y"].to_numpy(), allp["p"].to_numpy())
        metrics[f"{k}_rmse"] = rmse(allp["y"].to_numpy(), allp["p"].to_numpy())
    metrics["skill_vs_seasonal_naive"] = 1 - metrics["ridge_wape"] / metrics["seasonal_naive_7d_wape"]
    metrics["origins"], metrics["days_per_origin"] = origins, days
    return {"metrics": metrics, "errors": errors}


def sanity(df: pd.DataFrame, model: dict, n_feeders: int, horizon: int = 24) -> dict:
    """Release checks the gate requires: shape, no missing or negative values, stable on an edge case."""
    import time
    future = future_rows(df)
    p = predict(future, model)
    edge = future.head(horizon).copy()
    edge[[c for c in edge.columns if c.startswith("lag")]] = float("nan")      # no history at all
    try:
        edge_p = predict(edge, model)
        edge_ok = bool(np.all(np.isnan(edge_p) | (edge_p >= 0)))               # NaN is allowed, garbage is not
    except Exception:
        edge_ok = False
    times = []
    for _, g in list(future.groupby("feeder_id"))[:5]:                         # serving latency: one feeder, 24 h
        t0 = time.perf_counter()
        predict(g, model)
        times.append((time.perf_counter() - t0) * 1000)
    checks = {
        "shape_24h_per_feeder": len(p) == n_feeders * horizon,
        "no_missing": bool(np.all(np.isfinite(p))),
        "non_negative": bool(np.all(p >= 0)),
        "edge_case_no_history": edge_ok,
    }
    return {"passed": all(checks.values()), "checks": checks,
            "predict_ms": float(np.median(times)) if times else float("nan")}

