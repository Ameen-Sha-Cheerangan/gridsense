"""The stand-in champion: seasonal naive, registered when no champion exists, never fitted."""
import numpy as np
import pandas as pd

from app import batch
from app.model import standin
from app.model.ridge import predict, rolling_origin, sanity
from tests.test_ridge import synthetic


def test_standin_is_last_weeks_load_and_has_no_coefficients():
    df = synthetic()
    model = standin.build(df)
    assert model == {"kind": "seasonal_naive_7d", "feeders": ["F01", "F02"], "lags": [168], "trained": False}
    rows = df.dropna(subset=["lag168"]).head(50)
    assert np.allclose(predict(rows, model), rows["lag168"].clip(lower=0))


def test_standin_backtest_equals_the_baseline_a_trained_run_reports():
    df = synthetic()
    bt = standin.backtest(df, origins=2, days=7)
    ref = rolling_origin(df, origins=2, days=7)["metrics"]
    assert abs(bt["metrics"]["wape"] - ref["seasonal_naive_7d_wape"]) < 1e-12
    assert len(bt["errors"]) >= 2 * 14 and all(e["wape"] is not None for e in bt["errors"])


def test_standin_passes_the_gates_sanity_checks():
    df = synthetic()
    model = standin.build(df)
    checks = sanity(df, model, len(model["feeders"]))
    assert checks["passed"], checks["checks"]


class FakeMlflow:
    def __init__(self, champion=None):
        self.alias = {"champion": champion} if champion else {}
        self.logged, self.registered = {}, []

    def aliases(self, name):
        return dict(self.alias)

    def start_run(self, exp, name, tags=None):
        return {"run_id": "r1", "artifact_uri": "mlflow-artifacts:/1/r1/artifacts", "name": name}

    def log(self, run_id, params=None, metrics=None, tags=None):
        self.logged = {"params": params, "metrics": metrics, "tags": tags}

    def log_json_artifact(self, info, path, obj):
        self.artifact = obj
        return info["artifact_uri"] + "/model"

    def end_run(self, run_id):
        pass

    def register(self, name, source, run_id, tags=None):
        self.registered.append(tags)
        return "1"

    def set_alias(self, name, alias, version):
        self.alias[alias] = version


class FakeConn:
    def __init__(self):
        self.rows = []

    def execute(self, sql, params=None):
        class R:
            def fetchone(self_inner):
                return {"run_id": "PIPE-1"}
        return R()

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def executemany(self, sql, rows):
                conn.rows += list(rows)
        return C()


def test_registering_the_standin_records_the_gates_evidence_without_training(monkeypatch):
    df = synthetic()
    ml, conn = FakeMlflow(), FakeConn()
    monkeypatch.setattr(batch, "HOLDOUT_END", str(df.dropna(subset=["y"])["ts"].max()))
    model, version, extra = batch.register_standin(conn, df, ml)
    assert version == "load-forecaster-v1" and ml.alias == {"champion": "1"}
    assert ml.registered == [{"standin": "true", "trained": "false"}]
    m, t = ml.logged["metrics"], ml.logged["tags"]
    assert m["sanity_passed"] == 1 and m["wape"] > 0 and m["predict_ms"] >= 0 and m["model_bytes"] > 0
    assert {"git_sha", "data_version", "holdout_version"} <= set(t) and t["trained"] == "false"
    assert "coef" not in ml.artifact
    versions = {r[4] for r in conn.rows}
    assert versions == {"load-forecaster-v1", "seasonal-naive-7d"}     # its skill over the baseline is honestly 0


def test_an_existing_champion_is_never_replaced_by_the_standin(monkeypatch):
    df = synthetic()
    ml = FakeMlflow(champion="3")
    monkeypatch.setattr(batch, "load_champion", lambda ml: ({"kind": "ridge"}, "load-forecaster-v3"))
    model, version, extra = batch.register_standin(FakeConn(), df, ml)
    assert version == "load-forecaster-v3" and ml.registered == [] and extra == {"standin_registered": False}


def test_future_rows_are_forecast_by_the_standin():
    df = synthetic()
    fut = df[df["y"].isna()]
    p = predict(fut, standin.build(df))
    assert len(p) == 48 and np.all(np.isfinite(p)) and (pd.Series(p) >= 0).all()
