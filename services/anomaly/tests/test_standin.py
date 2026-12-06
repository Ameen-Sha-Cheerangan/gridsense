"""The stand-in champion: a peer-distance rule, registered when no champion exists, never fitted."""
import pandas as pd
import pytest

from app import batch
from app.model import pipeline
from tests.test_pipeline import synthetic


@pytest.fixture
def data(monkeypatch):
    d = synthetic()
    labels = pd.DataFrame({"meter_id": ["M000000", "M000001", "M000002", "M000003"], "y": [1, 0, 0, 0],
                           "inspected_on": [pd.Timestamp("2024-05-25")] * 4})
    d = pipeline.Data(d.daily, d.meters, d.feeder_gap, labels)
    monkeypatch.setattr(pipeline, "load", lambda conn: d)

    def no_training(*a, **k):
        raise AssertionError("the stand-in must not fit a model")
    monkeypatch.setattr(pipeline, "IsolationForest", no_training)
    monkeypatch.setattr(pipeline, "LogisticRegression", no_training)
    return d


def test_standin_ranks_the_zero_meter_first_without_fitting(data):
    result = pipeline.run_standin(None)
    assert result["rows"][0]["meter_id"] == "M000000"
    assert result["n_meters"] == 30 and result["features"] == ["peer_z", "zero_share"]
    assert pipeline.sanity(result, result["n_meters"])["passed"]


def test_standin_is_evaluated_on_the_fixed_holdout(data):
    m = pipeline.run_standin(None)["metrics"]
    assert m["labelled_meters"] == 4 and m["labelled_positives"] == 1 and m["standin_pr_auc"] == 1.0


class FakeMlflow:
    def __init__(self, champion=None, standin=False):
        self.alias = {"champion": champion} if champion else {}
        self.standin, self.logged, self.registered = standin, {}, []

    def aliases(self, name):
        return dict(self.alias)

    def version(self, name, v):
        return {"tags": [{"key": "standin", "value": "true"}] if self.standin else []}

    def start_run(self, exp, name, tags=None):
        return {"run_id": "r1", "artifact_uri": "mlflow-artifacts:/1/r1/artifacts"}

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

    def set_alias(self, name, alias, v):
        self.alias[alias] = v


class FakeConn:
    def execute(self, sql, params=None):
        class R:
            def fetchone(self):
                return {"run_id": "PIPE-1"}
        return R()


def test_registering_the_standin_records_the_gates_evidence(data):
    ml = FakeMlflow()
    result, version, extra = batch.register_standin(FakeConn(), ml)
    assert version == "anomaly-detector-v1" and ml.alias == {"champion": "1"}
    assert ml.registered == [{"standin": "true", "trained": "false"}]
    m, t = ml.logged["metrics"], ml.logged["tags"]
    assert m["blend_pr_auc"] == m["standin_pr_auc"] == 1.0          # the gate's metric name, the rule's value
    assert m["sanity_passed"] == 1 and m["score_seconds"] >= 0 and m["model_bytes"] > 0
    assert {"git_sha", "data_version", "holdout_version"} <= set(t) and t["trained"] == "false"
    assert ml.artifact["trained"] is False


def test_an_existing_champion_is_never_replaced(data):
    ml = FakeMlflow(champion="4")
    _, version, extra = batch.register_standin(FakeConn(), ml)
    assert version == "anomaly-detector-v4" and ml.registered == [] and extra == {"standin_registered": False}


def test_standin_champion_is_recognised_by_its_tag():
    assert batch.is_standin(FakeMlflow(champion="1", standin=True), "1")
    assert not batch.is_standin(FakeMlflow(champion="2"), "2")
