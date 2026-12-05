"""Stand-in champion that needs no training: seasonal naive, the load of the same hour one week earlier
(brief Figure 9's first baseline).

Models are trained offline and imported; the stack never trains. Until a trained model is imported, the nightly
score-only run registers this stand-in as champion when the registry has none, so forecasts are served and the
model gate has a champion, with the same evidence, to compare an imported model with. Nothing is fitted: the
"model" is the list of feeders it covers.
"""
import numpy as np
import pandas as pd

from app.model.ridge import IST, rmse, wape

KIND = "seasonal_naive_7d"


def build(df: pd.DataFrame) -> dict:
    return {"kind": KIND, "feeders": sorted(df.dropna(subset=["y"])["feeder_id"].unique()), "lags": [168],
            "trained": False}


def predict(df: pd.DataFrame) -> np.ndarray:
    """Same hour last week; an hour with no load a week earlier stays NaN (never invented)."""
    return np.clip(df["lag168"].to_numpy(dtype=float), 0, None)


def backtest(df: pd.DataFrame, origins: int = 4, days: int = 7, last: pd.Timestamp | None = None) -> dict:
    """WAPE and RMSE on the same window as ridge.rolling_origin (origins x days ending at `last`), with nothing
    fitted, plus per feeder-day errors for forecast_errors. The numbers equal the seasonal_naive_7d_* metrics a
    trained model's run reports on the same holdout."""
    newest = df.dropna(subset=["y"])["ts"].max()
    last = newest if last is None else min(pd.Timestamp(last), newest)
    start = last - pd.Timedelta(days=days * origins) + pd.Timedelta(hours=1)
    test = df[(df["ts"] >= start) & (df["ts"] < start + pd.Timedelta(days=days * origins))].dropna(subset=["y"]).copy()
    test["p"] = predict(test)
    y, p = test["y"].to_numpy(), test["p"].to_numpy()
    metrics = {"wape": wape(y, p), "rmse": rmse(y, p), "origins": origins, "days_per_origin": days}
    metrics["seasonal_naive_7d_wape"], metrics["seasonal_naive_7d_rmse"] = metrics["wape"], metrics["rmse"]
    test["day"] = test["ts"].dt.tz_convert(IST).dt.date
    errors = [{"feeder_id": f, "day": day, "wape": wape(g["y"].to_numpy(), g["p"].to_numpy()),
               "rmse": rmse(g["y"].to_numpy(), g["p"].to_numpy())}
              for (f, day), g in test.groupby(["feeder_id", "day"])]
    return {"metrics": metrics, "errors": errors}
