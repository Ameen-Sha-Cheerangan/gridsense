import numpy as np

from app.services.drift import error_drift, ks, label_drift, psi


def test_ks_identical_is_zero_and_shift_is_large():
    rng = np.random.default_rng(0)
    a = rng.normal(0, 1, 5000)
    assert ks(a, a) == 0
    assert ks(a, a + 2) > 0.6
    assert np.isnan(ks([], a))


def test_ks_and_psi_agree_on_direction():
    rng = np.random.default_rng(1)
    ref = rng.normal(50, 10, 4000)
    small, big = rng.normal(51, 10, 4000), rng.normal(70, 10, 4000)
    assert ks(ref, small) < ks(ref, big)
    assert psi(ref, small) < psi(ref, big)


def test_error_drift():
    assert error_drift(0.06, 0.05)["status"] == "stable"         # 1.2x
    assert error_drift(0.07, 0.05)["status"] == "drift"          # 1.4x
    assert error_drift(None, 0.05)["status"] == "no_data"


def test_label_drift_needs_enough_labels():
    assert label_drift((1, 2), (5, 40))["status"] == "no_data"
    assert label_drift((6, 10), (8, 40))["status"] == "drift"    # 60% vs 20%
    assert label_drift((3, 10), (8, 40))["status"] == "stable"   # 30% vs 20%
