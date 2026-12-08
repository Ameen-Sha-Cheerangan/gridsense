"""Offline training path (docs/decisions/0005): the snapshot export."""
import json

import numpy as np
import pandas as pd
import pytest

from app.model import pipeline
from app.offline import export as export_mod
from app.offline.snapshot import SnapshotError, read_tables
from tests.test_pipeline import synthetic


def synthetic_frames(label_day="2024-05-25") -> dict[str, pd.DataFrame]:
    """The six query results as the database returns them (dates as dates, outcomes as text)."""
    d = synthetic()
    daily = d.daily.assign(day=d.daily.day.dt.date)
    feeder = daily.groupby("day", as_index=False)["kwh"].sum().assign(feeder_id="F01")
    feeder["kwh"] = feeder["kwh"] / 0.9                                   # 10% of the feeder's energy unmetered
    labels = pd.DataFrame({"meter_id": ["M000000", "M000001", "M000002", "M000003", "M000004", "M000005"],
                           "inspected_on": [pd.Timestamp(label_day).date()] * 6,
                           "outcome": ["confirmed", "no_issue", "false_positive", "no_issue", "confirmed", "no_issue"]})
    days = sorted(daily["day"].unique())
    feeders = pd.DataFrame({"feeder_id": ["F01"], "zone": ["Z1"]})
    weather = pd.DataFrame({"zone": "Z1", "day": days, "temp_c": 26 + 5 * np.sin(np.arange(len(days)) / 9)})
    return {"meter_daily": daily, "meters": d.meters, "feeder_daily": feeder[["feeder_id", "day", "kwh"]],
            "inspection_labels": labels, "feeders": feeders, "weather_daily": weather}


class FramesConn:
    """Answers each query in pipeline.SOURCES with its table, as rows of dicts."""

    def __init__(self, tables):
        self.by_sql = {pipeline.SOURCES[n]: t.to_dict("records") for n, t in tables.items()}

    def execute(self, sql, params=None):
        rows = self.by_sql[sql]

        class R:
            def fetchall(self):
                return rows
        return R()


def features(tables) -> pd.DataFrame:
    d = pipeline.build(tables)
    return pipeline.features_at(d, d.daily.day.max() + pd.Timedelta(days=1))


def test_row_order_does_not_change_the_features():
    t = synthetic_frames()
    shuffled = {n: df.sample(frac=1, random_state=3) for n, df in t.items()}
    pd.testing.assert_frame_equal(features(t), features(shuffled))


def test_export_writes_tables_manifest_checksums_and_code(tmp_path):
    t = synthetic_frames()
    m = export_mod.export(FramesConn(t), tmp_path, git_sha="abc123", data_version="run-1")
    folder = tmp_path / m["snapshot_id"]
    assert m["snapshot_id"].startswith("anomaly-run-1-") and m["data_version"] == "run-1" and m["git_sha"] == "abc123"
    assert m["holdout_version"] == pipeline.HOLDOUT_VERSION
    assert {n: x["rows"] for n, x in m["tables"].items()} == {n: len(df) for n, df in t.items()}
    assert all(len(x["sha256"]) == 64 and (folder / x["file"]).is_file() for x in m["tables"].values())
    assert set(m["code"]) == set(export_mod.CODE_FILES) and (folder / "code/app/model/pipeline.py").is_file()
    req = (folder / "requirements-train.txt").read_text()
    assert "scikit-learn==" in req and "pyarrow==" in req
    assert json.loads((folder / "manifest.json").read_text())["content_id"] == m["content_id"]
    assert not list(tmp_path.glob(".*partial"))


def test_snapshot_gives_the_same_features_as_the_database(tmp_path):
    t = synthetic_frames()
    m = export_mod.export(FramesConn(t), tmp_path, git_sha="abc123", data_version="run-1")
    tables, _ = read_tables(tmp_path / m["snapshot_id"])
    pd.testing.assert_frame_equal(features(tables), features(t))


def test_same_data_same_snapshot_new_label_new_snapshot(tmp_path):
    first = export_mod.export(FramesConn(synthetic_frames()), tmp_path, "abc123", "run-1")
    again = export_mod.export(FramesConn(synthetic_frames()), tmp_path, "abc123", "run-1")
    assert again["snapshot_id"] == first["snapshot_id"] and again["already_exported"]
    t = synthetic_frames()
    t["inspection_labels"].loc[0, "outcome"] = "no_issue"                     # a console label changed the data
    assert export_mod.export(FramesConn(t), tmp_path, "abc123", "run-1")["snapshot_id"] != first["snapshot_id"]


def test_last_bit_differences_in_database_sums_keep_the_snapshot_id():
    """Postgres sums the hourly readings in any order, so two queries can differ by about 1e-14 kWh."""
    from app.offline.snapshot import content_id
    t = synthetic_frames()
    noisy = {**t, "meter_daily": t["meter_daily"].assign(kwh=t["meter_daily"]["kwh"] + 5e-14)}
    assert content_id(noisy) == content_id(t)
    moved = {**t, "meter_daily": t["meter_daily"].assign(kwh=t["meter_daily"]["kwh"] + 1e-6)}
    assert content_id(moved) != content_id(t)


def test_a_damaged_or_missing_file_is_refused(tmp_path):
    m = export_mod.export(FramesConn(synthetic_frames()), tmp_path, "abc123", "run-1")
    folder = tmp_path / m["snapshot_id"]
    with open(folder / "data/meters.parquet", "ab") as f:
        f.write(b"x")
    with pytest.raises(SnapshotError, match="meters.parquet does not match"):
        read_tables(folder)
    (folder / "data/meters.parquet").unlink()
    with pytest.raises(SnapshotError, match="missing"):
        read_tables(folder)


# ---- training (app/offline/train.py, pipeline.fit/evaluate/score) ----

def training_frames() -> dict[str, pd.DataFrame]:
    """Synthetic tables with enough holdout labels for the classifier (5 confirmed, 10 not)."""
    t = synthetic_frames()
    meters = [f"M{m:06d}" for m in range(15)]
    t["inspection_labels"] = pd.DataFrame({"meter_id": meters, "inspected_on": [pd.Timestamp("2024-05-25").date()] * 15,
                                           "outcome": ["confirmed"] * 5 + ["no_issue"] * 10})
    return t


@pytest.fixture
def snapshot(tmp_path):
    m = export_mod.export(FramesConn(training_frames()), tmp_path / "snap", "abc123", "run-1")
    return tmp_path / "snap" / m["snapshot_id"]


def no_fitting(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("must not fit")
    for name in ("IsolationForest", "LogisticRegression", "StandardScaler"):
        monkeypatch.setattr(pipeline, name, refuse)


def test_fit_then_evaluate_and_score_fit_nothing(monkeypatch):
    d = pipeline.build(training_frames())
    model = pipeline.fit(d, seed=7)
    assert len(model["holdout_folds"]) == 5 and model["classifier"] is not None
    no_fitting(monkeypatch)
    m = pipeline.evaluate(model, d)
    assert m["labelled_meters"] == 15 and m["labelled_positives"] == 5 and 0 <= m["blend_pr_auc"] <= 1
    r = pipeline.score(model, d)
    assert pipeline.sanity(r, r["n_meters"])["passed"]


def test_stored_model_gives_the_same_numbers_after_reload():
    d = pipeline.build(training_frames())
    model = pipeline.fit(d)
    again = pipeline.load_model(pipeline.dump_model(model))
    assert pipeline.evaluate(again, d) == pipeline.evaluate(model, d)
    assert pipeline.score(again, d)["rows"] == pipeline.score(model, d)["rows"]


def test_evaluate_refuses_a_different_holdout():
    model = pipeline.fit(pipeline.build(training_frames()))
    t = training_frames()
    t["inspection_labels"].loc[5, "outcome"] = "confirmed"              # an outcome changed since training
    with pytest.raises(ValueError, match="holdout mismatch"):
        pipeline.evaluate(model, pipeline.build(t))


def test_load_model_refuses_other_objects():
    import io

    import joblib
    buf = io.BytesIO()
    joblib.dump({"kind": "something-else"}, buf)
    with pytest.raises(ValueError, match="not an anomaly blend model"):
        pipeline.load_model(buf.getvalue())


def test_train_writes_model_and_metadata_with_fixed_seeds(snapshot, tmp_path):
    from app.offline.train import train
    a = train(snapshot, tmp_path / "models")
    b = train(snapshot, tmp_path / "models2")
    folder = tmp_path / "models" / a["model_id"]
    assert (folder / "model.joblib").stat().st_size == a["artifact"]["bytes"]
    assert json.loads((folder / "metadata.json").read_text())["artifact"]["sha256"] == a["artifact"]["sha256"]
    assert a["metrics"] == b["metrics"] and a["coefficients"] == b["coefficients"]      # fixed seeds
    assert a["snapshot"]["data_version"] == "run-1" and a["code"]["git_sha"] == "abc123"
    assert a["holdout_version"] == pipeline.HOLDOUT_VERSION and a["sanity"]["passed"] and a["seed"] == 7
    assert a["trained_where"] in ("colab", "local")


def test_train_refuses_another_scikit_learn(snapshot, tmp_path):
    from app.offline.train import TrainError, train
    manifest = json.loads((snapshot / "manifest.json").read_text())
    manifest["environment"]["packages"]["scikit-learn"] = "0.0.1"
    (snapshot / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(TrainError, match="requirements-train.txt"):
        train(snapshot, tmp_path / "models")


def test_train_runs_from_the_snapshot_alone(snapshot, tmp_path):
    """As in Colab: the snapshot's own code/ folder, no repository on the path."""
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    out = subprocess.run([sys.executable, "-B", "-m", "app.offline.train", "--snapshot", "..", "--out", str(tmp_path / "m")],
                         cwd=snapshot / "code", env=env, capture_output=True, text=True, timeout=300)
    assert out.returncode == 0, out.stderr
    summary = json.loads(out.stdout[:out.stdout.rindex("}") + 1])
    assert summary["sanity_passed"] and summary["snapshot"] == snapshot.name
    assert (tmp_path / "m").is_dir() and len(list((tmp_path / "m").glob("*/model.joblib"))) == 1


# ---- import (app/offline/import_model.py) and nightly scoring of an imported champion (app/batch.py) ----

class RegistryFake:
    """MLflow as far as the import and the score-only run use it: runs, artifacts, versions, aliases."""

    def __init__(self, champion=None):
        self.alias = {"champion": champion} if champion else {}
        self.versions, self.artifacts, self.logged = {}, {}, None

    def start_run(self, exp, name, tags=None):
        return {"run_id": "r9", "artifact_uri": "mlflow-artifacts:/1/r9/artifacts"}

    def log(self, run_id, params=None, metrics=None, tags=None):
        self.logged = {"params": params, "metrics": metrics, "tags": tags}

    def log_artifact_bytes(self, info, path, data, content_type=None):
        self.artifacts[f"{info['artifact_uri']}/{path}"] = data
        return f"{info['artifact_uri']}/{path.rsplit('/', 1)[0]}"

    def log_json_artifact(self, info, path, obj):
        return self.log_artifact_bytes(info, path, json.dumps(obj, default=str).encode())

    def read_artifact_bytes(self, uri, path):
        import httpx
        if f"{uri}/{path}" not in self.artifacts:
            raise httpx.HTTPStatusError("404", request=httpx.Request("GET", "http://x"),
                                        response=httpx.Response(404))
        return self.artifacts[f"{uri}/{path}"]

    def end_run(self, run_id):
        pass

    def aliases(self, name):
        return dict(self.alias)

    def register(self, name, source, run_id, tags=None):
        v = str(len(self.versions) + 2)
        self.versions[v] = {"source": source, "tags": [{"key": k, "value": x} for k, x in (tags or {}).items()]}
        return v

    def set_alias(self, name, alias, v):
        self.alias[alias] = v

    def version(self, name, v):
        return self.versions.get(v, {"source": "mlflow-artifacts:/1/r0/artifacts/model", "tags": []})


class RecordingConn:
    """Answers lineage's query and records the scores and the release row."""

    def __init__(self):
        self.inserts, self.scores = [], []

    def execute(self, sql, params=None):
        if sql.startswith("INSERT INTO model_releases"):
            self.inserts.append(params)

        class R:
            def fetchone(self):
                return {"run_id": "run-now"}
        return R()

    def cursor(self):
        conn = self

        class C:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def executemany(self, sql, rows):
                conn.scores.extend(rows)
        return C()


@pytest.fixture
def trained(snapshot, tmp_path, monkeypatch):
    """A model folder written by train.py, and the stack's database serving the same tables."""
    from app.offline.train import train
    meta = train(snapshot, tmp_path / "models")
    monkeypatch.setattr(pipeline, "load", lambda conn: pipeline.build(training_frames()))
    return tmp_path / "models" / meta["model_id"]


def test_import_registers_a_challenger_with_the_gates_evidence(trained):
    from app.offline.import_model import import_model
    ml, conn = RegistryFake(champion="1"), RecordingConn()
    out = import_model(conn, ml, trained, by="tester")
    assert out["version"] == "2" and ml.alias == {"champion": "1", "challenger": "2"}     # champion untouched
    assert out["reproduced"] and out["blend_pr_auc"] == out["offline_blend_pr_auc"]
    m, t = ml.logged["metrics"], ml.logged["tags"]
    assert m["sanity_passed"] == 1 and m["score_seconds"] >= 0 and m["model_bytes"] == len(
        (trained / "model.joblib").read_bytes()) and "blend_pr_auc" in m
    assert t["data_version"] == "run-1" and t["holdout_version"] == pipeline.HOLDOUT_VERSION and t["git_sha"]
    assert t["imported"] == "true" and t["snapshot_id"].startswith("anomaly-run-1-")
    assert ml.versions["2"]["source"] + "/model.joblib" in ml.artifacts
    model, from_v, to_v, by, reason, detail = conn.inserts[0]           # the 'register' row
    assert (model, from_v, to_v, by) == ("anomaly-detector", "1", "2", "tester") and "re-scored here" in reason
    assert json.loads(detail)["evidence"]["reproduced"] == 1
    assert {r[5] for r in conn.scores} == {"anomaly-detector-v2"} and len(conn.scores) == 30


def test_import_with_no_champion_still_only_registers_a_challenger(trained):
    from app.offline.import_model import import_model
    ml = RegistryFake()
    import_model(RecordingConn(), ml, trained)
    assert ml.alias == {"challenger": "2"}


@pytest.mark.parametrize("damage, message", [
    ("tamper", "does not match the sha256"),
    ("sklearn", "scikit-learn"),
    ("pipeline", "other pipeline code"),
    ("holdout", "holdout mismatch"),
])
def test_import_refuses_and_registers_nothing(trained, monkeypatch, damage, message):
    from app.offline.import_model import ImportRefused, import_model
    meta_path = trained / "metadata.json"
    meta = json.loads(meta_path.read_text())
    if damage == "tamper":
        with open(trained / "model.joblib", "ab") as f:
            f.write(b"x")
    elif damage == "sklearn":
        meta["environment"]["packages"]["scikit-learn"] = "0.0.1"
    elif damage == "pipeline":
        meta["code"]["pipeline_sha256"] = "0" * 64
    else:
        t = training_frames()
        t["inspection_labels"].loc[6, "outcome"] = "confirmed"
        monkeypatch.setattr(pipeline, "load", lambda conn: pipeline.build(t))
    meta_path.write_text(json.dumps(meta))
    ml, conn = RegistryFake(champion="1"), RecordingConn()
    with pytest.raises(ImportRefused, match=message):
        import_model(conn, ml, trained)
    assert ml.versions == {} and ml.alias == {"champion": "1"} and conn.inserts == [] and conn.scores == []


def test_nightly_scoring_applies_the_stored_champion_and_fits_nothing(trained, monkeypatch):
    from app import batch
    from app.offline.import_model import import_model
    ml = RegistryFake(champion="1")
    import_model(RecordingConn(), ml, trained)
    ml.alias = {"champion": "2"}                                       # the gate promoted it
    no_fitting(monkeypatch)
    conn = RecordingConn()
    out = batch.score_only(conn, ml)
    assert out["model_version"] == "anomaly-detector-v2" and out["model"] == pipeline.MODEL_KIND
    assert out["sanity"]["passed"] and {r[5] for r in conn.scores} == {"anomaly-detector-v2"}


def test_a_trained_champion_without_a_stored_model_fails_loudly(monkeypatch):
    from app import batch
    monkeypatch.setattr(pipeline, "load", lambda conn: pipeline.build(training_frames()))
    no_fitting(monkeypatch)
    with pytest.raises(RuntimeError, match="import an offline-trained model"):
        batch.score_only(RecordingConn(), RegistryFake(champion="1"))
