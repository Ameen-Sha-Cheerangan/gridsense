"""Model gate and one-step rollback, brief section 8.1 and Figure 6 (policy: docs/decisions/0003-model-gate.md).

Every registered model has a 'champion' alias (served) and may have a 'challenger' (newly trained).
A challenger is promoted only if ALL of these hold (the brief's four conditions, written as code):
  1. scored on the same fixed, versioned holdout as the champion   (tag holdout_version)
  2. better than the champion by the margin delta                   (gate metric, direction, delta)
  3. passes the sanity tests                                        (metric sanity_passed = 1)
  4. meets the service's latency and size budget                    (metrics predict_ms / score_seconds, model_bytes)
  5. training run, data version and code commit recorded             (tags git_sha, data_version, holdout_version)
If the holdout changed, the two numbers are not comparable: the decision is 'needs_reevaluation', the champion stays
and the challenger keeps its alias. An admin may then accept the new holdout explicitly (accept_new_holdout=True):
the challenger is promoted if every check except the comparison passes, and the release records who accepted it.
rollback(): re-point 'champion' to the previous champion, recorded at each promotion.
Run from the API (admin) or the command line:  python -m app.services.model_gate gate load-forecaster
"""
import json
import sys

from app.core.mlflow_rest import MlflowRest

GATES = {
    "load-forecaster": {"metric": "wape", "direction": "lower", "delta": 0.02,
                        "budgets": {"predict_ms": 250.0, "model_bytes": 2_000_000}},
    "anomaly-detector": {"metric": "blend_pr_auc", "direction": "higher", "delta": 0.0,
                         "budgets": {"score_seconds": 900.0, "model_bytes": 5_000_000}},
}
DEFAULT_GATE = {"metric": "score", "direction": "higher", "delta": 0.0, "budgets": {}}
LINEAGE_TAGS = ("git_sha", "data_version", "holdout_version")
HISTORY_TAG = "champion_history"


def _run(ml: MlflowRest, name: str, version: str) -> dict:
    """Metrics and tags of the training run behind a registered version."""
    run = ml.get_run(ml.version(name, version)["run_id"])
    data = run.get("data", {})
    return {"run_id": run.get("info", {}).get("run_id"),
            "metrics": {m["key"]: float(m["value"]) for m in data.get("metrics", [])},
            "tags": {t["key"]: t["value"] for t in data.get("tags", [])}}


def _metric(ml: MlflowRest, name: str, version: str, metric: str) -> float | None:
    return _run(ml, name, version)["metrics"].get(metric)


def decide(champion: float | None, challenger: float | None, direction: str, delta: float) -> tuple[bool, str]:
    """Promote only if the challenger clears the margin AND is strictly better: a tie keeps the champion."""
    if challenger is None:
        return False, "challenger has no value for the gate metric"
    if champion is None:
        return True, "no champion metric to beat"
    if direction == "lower":
        bar = (1 - delta) * champion
        return challenger <= bar and challenger < champion, f"challenger {challenger:.4f} vs bar {bar:.4f} (= (1 - {delta}) x champion {champion:.4f})"
    bar = (1 + delta) * champion
    return challenger >= bar and challenger > champion, f"challenger {challenger:.4f} vs bar {bar:.4f} (= (1 + {delta}) x champion {champion:.4f})"


def evaluate(cfg: dict, champ: dict | None, chall: dict, accept_new_holdout: bool = False) -> dict:
    """All gate checks, each {passed, detail}. Pure: no MLflow calls, so it is unit-tested directly."""
    checks: dict[str, dict] = {}
    cm, ct = chall["metrics"], chall["tags"]
    budgets = cfg.get("budgets", {})

    missing = [t for t in LINEAGE_TAGS if not ct.get(t)]
    checks["lineage_recorded"] = {"passed": not missing,
                                  "detail": "commit, data version and holdout recorded" if not missing else f"missing tags: {missing}"}
    checks["sanity"] = {"passed": cm.get("sanity_passed") == 1.0,
                        "detail": ct.get("sanity_checks", "sanity_passed metric missing")}
    over = {k: cm.get(k) for k, limit in budgets.items() if cm.get(k) is None or cm[k] > limit}
    checks["budget"] = {"passed": not over,
                        "detail": ("within " + ", ".join(f"{k} <= {v:g}" for k, v in budgets.items())) if not over
                        else f"over budget or not measured: {over}"}
    same = champ is None or champ["tags"].get("holdout_version") == ct.get("holdout_version")
    checks["same_holdout"] = {"passed": same,
                              "detail": ct.get("holdout_version", "?") if same else
                              f"champion {champ['tags'].get('holdout_version')!r} vs challenger {ct.get('holdout_version')!r}"}
    passed, why = decide(champ["metrics"].get(cfg["metric"]) if champ else None, cm.get(cfg["metric"]),
                         cfg["direction"], cfg["delta"])
    checks["beats_champion"] = {"passed": passed, "detail": why}

    if not same and accept_new_holdout:
        # Re-baseline: the old champion's number is on another holdout, so only the absolute checks apply.
        absolute = ("lineage_recorded", "sanity", "budget")
        decision = "promote" if all(checks[k]["passed"] for k in absolute) else "reject"
        checks["same_holdout"]["detail"] += " (new holdout accepted by an admin)"
    elif not same:
        decision = "needs_reevaluation"
    else:
        decision = "promote" if all(c["passed"] for c in checks.values()) else "reject"
    return {"decision": decision, "checks": checks}


def _history(ml: MlflowRest, name: str) -> list[str]:
    try:
        return json.loads(ml.model_tags(name).get(HISTORY_TAG, "[]"))
    except Exception:
        return []


def gate(ml: MlflowRest, name: str, apply: bool = True, accept_new_holdout: bool = False) -> dict:
    cfg = GATES.get(name, DEFAULT_GATE)
    aliases = ml.aliases(name)
    champ_v, chall_v = aliases.get("champion"), aliases.get("challenger")
    if not chall_v:
        return {"model": name, "decision": "nothing_to_gate", "champion": champ_v, "challenger": None, "applied": False}
    champ = _run(ml, name, champ_v) if champ_v else None
    chall = _run(ml, name, chall_v)
    ev = evaluate(cfg, champ, chall, accept_new_holdout)
    failed = [f"{k}: {v['detail']}" for k, v in ev["checks"].items() if not v["passed"]]
    if accept_new_holdout and ev["decision"] == "promote":
        failed = [f"re-baselined on {chall['tags'].get('holdout_version')}"]
    result = {"model": name, "metric": cfg["metric"], "direction": cfg["direction"], "delta": cfg["delta"],
              "champion": champ_v, "champion_value": champ["metrics"].get(cfg["metric"]) if champ else None,
              "challenger": chall_v, "challenger_value": chall["metrics"].get(cfg["metric"]),
              "decision": ev["decision"], "checks": ev["checks"],
              "reason": "; ".join(failed) or ev["checks"]["beats_champion"]["detail"], "applied": False}
    if apply:
        if ev["decision"] == "promote":
            hist = _history(ml, name) + ([champ_v] if champ_v else [])
            ml.set_model_tag(name, HISTORY_TAG, json.dumps(hist[-20:]))
            ml.set_alias(name, "champion", chall_v)
        if ev["decision"] in ("promote", "reject"):
            ml.delete_alias(name, "challenger")             # decided: no longer a challenger
        result["applied"] = True                             # needs_reevaluation keeps it for an admin to settle
    return result


def rollback(ml: MlflowRest, name: str) -> dict:
    hist = _history(ml, name)
    current = ml.aliases(name).get("champion")
    if not hist:
        return {"model": name, "rolled_back": False, "reason": "no previous champion recorded", "champion": current}
    previous = hist.pop()
    ml.set_alias(name, "champion", previous)
    ml.set_model_tag(name, HISTORY_TAG, json.dumps(hist))
    return {"model": name, "rolled_back": True, "from_version": current, "to_version": previous}


if __name__ == "__main__":
    import os

    action, model = sys.argv[1], sys.argv[2]
    client = MlflowRest(os.environ.get("MLFLOW_TRACKING_URI", "http://localhost:5000"))
    print(json.dumps(gate(client, model) if action == "gate" else rollback(client, model), indent=2))
