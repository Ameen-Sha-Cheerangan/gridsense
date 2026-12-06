"""A stand-in champion (needs no training) is served, and monitoring reports it as "retrain needed"."""
from app.services import platform_service as svc


class FakeMlflow:
    def __init__(self, *a, **k):
        pass

    def aliases(self, name):
        return {"load-forecaster": {"champion": "1"}, "anomaly-detector": {"champion": "2"}}[name]

    def version(self, name, version):
        standin = name == "load-forecaster"
        return {"tags": [{"key": "standin", "value": "true"}] if standin else [{"key": "other", "value": "x"}]}


def test_standin_champion_is_recognised(monkeypatch):
    monkeypatch.setattr(svc, "MlflowRest", FakeMlflow)
    served, standins = svc._served_versions("http://mlflow")
    assert served == {"load-forecaster": "load-forecaster-v1", "anomaly-detector": "anomaly-detector-v2"}
    assert standins == {"load-forecaster"}


def test_monitoring_marks_a_standin_champion_as_retrain_needed(monkeypatch):
    monkeypatch.setattr(svc, "MlflowRest", FakeMlflow)
    monkeypatch.setattr(svc.repo, "error_windows", lambda conn: [])
    monkeypatch.setattr(svc.repo, "label_windows", lambda conn: {"rc": 0, "rn": 0, "fc": 0, "fn": 0, "last_day": None})
    monkeypatch.setattr(svc, "staleness", lambda conn: [])
    monkeypatch.setattr(svc, "drift_report", lambda conn, fresh=False: {"items": []})
    rep = svc.monitoring_report(None, "http://mlflow")
    assert rep["standin_champions"] == ["load-forecaster"]
    assert rep["retrain"]["load-forecaster"]["needed"] is True
    assert "stand-in" in rep["retrain"]["load-forecaster"]["reasons"][0]
    assert rep["retrain"]["anomaly-detector"] == {"needed": False, "reasons": []}


def test_without_mlflow_nothing_is_flagged():
    assert svc._served_versions(None) == ({}, set())
