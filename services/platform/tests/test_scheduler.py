from datetime import datetime

from pipeline import scheduler


def test_seconds_until_later_today():
    now = datetime(2026, 12, 4, 1, 0, tzinfo=scheduler.IST)
    assert scheduler.seconds_until(2, now) == 3600


def test_seconds_until_rolls_to_tomorrow():
    now = datetime(2026, 12, 4, 3, 0, tzinfo=scheduler.IST)
    assert scheduler.seconds_until(2, now) == 23 * 3600


def test_pipeline_retries_with_backoff(monkeypatch):
    results = iter([False, False, True])
    monkeypatch.setattr(scheduler, "_module", lambda name: next(results))
    waits = []
    out = scheduler.run_pipeline(attempts=3, backoff=60, sleep=waits.append)
    assert out == {"ok": True, "attempts": 3} and waits == [60, 120]


def test_pipeline_gives_up(monkeypatch):
    monkeypatch.setattr(scheduler, "_module", lambda name: False)
    out = scheduler.run_pipeline(attempts=2, backoff=1, sleep=lambda s: None)
    assert out == {"ok": False, "attempts": 2}


def test_failed_pipeline_skips_everything(monkeypatch):
    monkeypatch.setattr(scheduler, "run_pipeline", lambda: {"ok": False, "attempts": 3})
    called = []
    monkeypatch.setattr(scheduler, "run_batch", lambda *a, **k: called.append(a) or {"ok": True})
    report = scheduler.nightly()
    assert report["pipeline"]["ok"] is False and "models" not in report and not called


def test_plan_follows_monitoring_triggers():
    mon = {"retrain": {"load-forecaster": {"needed": True, "reasons": ["error drift: recent WAPE 1.4x"]},
                       "anomaly-detector": {"needed": False, "reasons": []}}}
    p = scheduler.plan(mon, policy="triggered")
    assert p["load-forecaster"]["retrain"] is True
    assert p["anomaly-detector"]["retrain"] is False


def test_plan_without_monitoring_only_scores():
    p = scheduler.plan(None, policy="triggered")
    assert not any(v["retrain"] for v in p.values())


def test_plan_always_retrains():
    p = scheduler.plan(None, policy="always")
    assert all(v["retrain"] for v in p.values())


def test_default_policy_is_off_and_a_trigger_is_only_reported():
    assert scheduler.RETRAIN_POLICY == "off"
    mon = {"retrain": {"load-forecaster": {"needed": True, "reasons": ["no champion registered"]},
                       "anomaly-detector": {"needed": False, "reasons": []}}}
    p = scheduler.plan(mon, policy="off")
    assert p["load-forecaster"] == {"retrain": False, "retrain_needed": True, "reasons": ["no champion registered"]}
    assert p["anomaly-detector"]["retrain"] is False and p["anomaly-detector"]["retrain_needed"] is False


def test_unknown_policy_never_trains():
    mon = {"retrain": {m: {"needed": True, "reasons": ["x"]} for m in scheduler.MODELS}}
    assert not any(v["retrain"] for v in scheduler.plan(mon, policy="sometimes").values())


def _fake_cycle(monkeypatch, mon):
    calls = {"pipeline": 0, "batches": [], "gates": []}

    def pipeline():
        calls["pipeline"] += 1
        return {"ok": True, "attempts": 1}
    monkeypatch.setattr(scheduler, "run_pipeline", pipeline)
    monkeypatch.setattr(scheduler, "_module", lambda name: True)
    monkeypatch.setattr(scheduler, "monitoring", lambda *a: mon)
    monkeypatch.setattr(scheduler, "run_batch",
                        lambda http, base, path, h, retrain: calls["batches"].append((path, retrain)) or {"ok": True})
    monkeypatch.setattr(scheduler, "gate", lambda *a: calls["gates"].append(a) or {})
    return calls


def test_nightly_with_triggers_scores_only_and_never_gates(monkeypatch):
    mon = {"retrain": {m: {"needed": True, "reasons": ["no champion registered"]} for m in scheduler.MODELS}}
    calls = _fake_cycle(monkeypatch, mon)
    report = scheduler.nightly()
    assert calls["pipeline"] == 1 and len(calls["batches"]) == 2
    assert all(retrain is False for _, retrain in calls["batches"]) and not calls["gates"]
    assert all(m["retrain_needed"] for m in report["models"].values())


def test_first_start_loads_the_data_when_no_load_succeeded(monkeypatch):
    calls = _fake_cycle(monkeypatch, {"retrain": {}})
    monkeypatch.setattr(scheduler, "data_loaded", lambda dsn: False)
    out = scheduler.first_start()
    assert out["action"] == "load and score" and calls["pipeline"] == 1
    assert [r for _, r in calls["batches"]] == [False, False] and scheduler.first_start_ok(out)


def test_first_start_scores_without_loading_when_a_champion_is_missing(monkeypatch):
    calls = _fake_cycle(monkeypatch, {"retrain": {}})
    monkeypatch.setattr(scheduler, "data_loaded", lambda dsn: True)
    monkeypatch.setattr(scheduler, "models_without_champion", lambda uri: ["load-forecaster"])
    out = scheduler.first_start()
    assert out["action"] == "score" and calls["pipeline"] == 0 and len(calls["batches"]) == 2


def test_first_start_does_nothing_on_a_loaded_stack(monkeypatch):
    calls = _fake_cycle(monkeypatch, {"retrain": {}})
    monkeypatch.setattr(scheduler, "data_loaded", lambda dsn: True)
    monkeypatch.setattr(scheduler, "models_without_champion", lambda uri: [])
    out = scheduler.first_start()
    assert out["action"].startswith("none") and calls["pipeline"] == 0 and not calls["batches"]


def test_first_start_loads_when_the_database_cannot_be_read(monkeypatch):
    calls = _fake_cycle(monkeypatch, {"retrain": {}})

    def boom(dsn):
        raise OSError("db not ready")
    monkeypatch.setattr(scheduler, "data_loaded", boom)
    assert scheduler.first_start()["action"] == "load and score" and calls["pipeline"] == 1


def test_first_start_not_ok_when_a_model_run_failed():
    result = {"report": {"pipeline": {"ok": True}, "models": {"a": {"run": {"ok": True}}, "b": {"run": {"ok": False}}}}}
    assert not scheduler.first_start_ok(result)
