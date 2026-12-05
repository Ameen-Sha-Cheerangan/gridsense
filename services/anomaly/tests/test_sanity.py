from app.model.pipeline import sanity


def _result(scores):
    return {"rows": [{"meter_id": f"M{i}", "score": s, "rank": i + 1} for i, s in enumerate(scores)]}


def test_good_result_passes():
    assert sanity(_result([0.9, 0.5, 0.1]), 3)["passed"]


def test_missing_meter_fails():
    out = sanity(_result([0.9, 0.5]), 3)
    assert not out["passed"] and not out["checks"]["one_row_per_meter"]


def test_out_of_range_or_nan_fails():
    assert not sanity(_result([1.2, 0.5, 0.1]), 3)["checks"]["scores_finite_0_1"]
    assert not sanity(_result([float("nan"), 0.5, 0.1]), 3)["checks"]["scores_finite_0_1"]


def test_constant_scores_fail():
    assert not sanity(_result([0.5, 0.5, 0.5]), 3)["checks"]["not_constant"]


def test_empty_fails():
    assert not sanity({"rows": []}, 0)["passed"]
