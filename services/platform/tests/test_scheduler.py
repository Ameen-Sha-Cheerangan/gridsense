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
