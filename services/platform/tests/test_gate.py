import json

from app.services.model_gate import GATES, decide, evaluate, gate, rollback


def test_lower_is_better_needs_margin():
    assert decide(0.10, 0.097, "lower", 0.02)[0] is True        # 0.097 <= 0.098
    assert decide(0.10, 0.099, "lower", 0.02)[0] is False


def test_higher_is_better():
    assert decide(0.50, 0.56, "higher", 0.0)[0] is True
    assert decide(0.50, 0.49, "higher", 0.0)[0] is False


def test_tie_keeps_champion():
    assert decide(0.56, 0.56, "higher", 0.0)[0] is False
    assert decide(0.054, 0.054, "lower", 0.0)[0] is False


def test_missing_values():
    assert decide(None, 0.1, "lower", 0.02)[0] is True
    assert decide(0.1, None, "lower", 0.02)[0] is False


EVIDENCE = {"sanity_passed": 1.0, "predict_ms": 12.0, "model_bytes": 40_000}
TAGS = {"git_sha": "abc1234", "data_version": "run-1", "holdout_version": "load-holdout-v1"}


class FakeMl:
    def __init__(self, champion_wape, challenger_wape):
        self.alias = {"champion": "1", "challenger": "2"}
        self.tags = {}
        self.vals = {"1": champion_wape, "2": challenger_wape}

    def aliases(self, name):
        return dict(self.alias)

    def version(self, name, v):
        return {"run_id": v}

    def get_run(self, run_id):
        metrics = {"wape": self.vals[run_id], **EVIDENCE}
        return {"info": {"run_id": run_id},
                "data": {"metrics": [{"key": k, "value": v} for k, v in metrics.items()],
                         "tags": [{"key": k, "value": v} for k, v in TAGS.items()]}}

    def set_alias(self, name, alias, v):
        self.alias[alias] = v

    def delete_alias(self, name, alias):
        self.alias.pop(alias, None)

    def set_model_tag(self, name, k, v):
        self.tags[k] = v

    def model_tags(self, name):
        return self.tags


def test_promote_then_rollback():
    ml = FakeMl(0.07, 0.05)
    r = gate(ml, "load-forecaster")
    assert r["decision"] == "promote" and ml.alias == {"champion": "2"}
    assert json.loads(ml.tags["champion_history"]) == ["1"]
    back = rollback(ml, "load-forecaster")
    assert back["to_version"] == "1" and ml.alias["champion"] == "1"


def test_reject_keeps_champion():
    ml = FakeMl(0.05, 0.07)
    r = gate(ml, "load-forecaster")
    assert r["decision"] == "reject" and ml.alias == {"champion": "1"}


def _run(wape, **over):
    metrics = {"wape": wape, **EVIDENCE}
    tags = dict(TAGS)
    for k, v in over.items():
        (tags if k in TAGS else metrics)[k] = v
    return {"metrics": {k: v for k, v in metrics.items() if v is not None},
            "tags": {k: v for k, v in tags.items() if v is not None}}


CFG = GATES["load-forecaster"]


def test_all_checks_pass_promotes():
    assert evaluate(CFG, _run(0.07), _run(0.05))["decision"] == "promote"


def test_failed_sanity_rejects_even_if_better():
    ev = evaluate(CFG, _run(0.07), _run(0.05, sanity_passed=0.0))
    assert ev["decision"] == "reject" and not ev["checks"]["sanity"]["passed"]


def test_over_latency_budget_rejects():
    ev = evaluate(CFG, _run(0.07), _run(0.05, predict_ms=900.0))
    assert ev["decision"] == "reject" and not ev["checks"]["budget"]["passed"]


def test_unmeasured_budget_rejects():
    assert evaluate(CFG, _run(0.07), _run(0.05, model_bytes=None))["decision"] == "reject"


def test_missing_lineage_rejects():
    ev = evaluate(CFG, _run(0.07), _run(0.05, git_sha=None))
    assert ev["decision"] == "reject" and "git_sha" in ev["checks"]["lineage_recorded"]["detail"]


def test_different_holdout_is_not_comparable():
    ev = evaluate(CFG, _run(0.07), _run(0.01, holdout_version="load-holdout-v2"))
    assert ev["decision"] == "needs_reevaluation"


def test_first_model_needs_only_its_own_checks():
    assert evaluate(CFG, None, _run(0.05))["decision"] == "promote"


def test_admin_can_accept_a_new_holdout():
    champ, chall = _run(0.07), _run(0.09, holdout_version="load-holdout-v2")   # worse number, other holdout
    ev = evaluate(CFG, champ, chall, accept_new_holdout=True)
    assert ev["decision"] == "promote"


def test_accepting_a_holdout_still_needs_sanity():
    ev = evaluate(CFG, _run(0.07), _run(0.05, holdout_version="v2", sanity_passed=0.0), accept_new_holdout=True)
    assert ev["decision"] == "reject"


def test_needs_reevaluation_keeps_the_challenger(monkeypatch):
    import app.services.model_gate as mg
    ml = FakeMl(0.07, 0.05)
    monkeypatch.setattr(mg, "_run", lambda m, n, v: _run(0.07) if v == "1" else _run(0.05, holdout_version="v2"))
    assert mg.gate(ml, "load-forecaster")["decision"] == "needs_reevaluation"
    assert ml.alias.get("challenger") == "2" and ml.alias["champion"] == "1"
    assert mg.gate(ml, "load-forecaster", accept_new_holdout=True)["decision"] == "promote"
    assert ml.alias["champion"] == "2" and "challenger" not in ml.alias
