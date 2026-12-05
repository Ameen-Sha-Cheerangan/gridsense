"""Drift statistics (brief section 8.1, "Behind the algorithm"). Pure functions, no FastAPI or database imports.

Three kinds of drift, three detectors:
  data (covariate) drift  -> psi(), ks()             inputs now vs inputs in the reference window; needs no labels
  concept drift           -> error_drift()           recent forecast error vs earlier error, once actuals arrive
  label (prior) drift     -> label_drift()           rate of confirmed inspections, recent vs earlier
"""
import numpy as np

EPS = 1e-6

# Thresholds. The brief calls the PSI bands conventions to calibrate on our own data; see docs/decisions/0004.
PSI_MODERATE, PSI_MAJOR = 0.1, 0.25
KS_MAJOR = 0.2                 # largest CDF gap; with thousands of points any gap is "significant", so use size
ERROR_DRIFT_RATIO = 1.25       # recent WAPE more than 25% above the reference WAPE
LABEL_DRIFT_POINTS = 0.15      # confirmed rate moved by more than 15 percentage points
MIN_LABELS = 5                 # below this a rate is noise


def _clean(x) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    return x[~np.isnan(x)]


def psi(reference, current, bins: int = 10) -> float:
    """PSI = sum((A - E) * ln(A / E)) over bins cut at the reference sample's quantiles."""
    reference, current = _clean(reference), _clean(current)
    if len(reference) < bins or len(current) < bins:
        return float("nan")
    edges = np.unique(np.quantile(reference, np.linspace(0, 1, bins + 1)))
    edges[0], edges[-1] = -np.inf, np.inf
    e = np.histogram(reference, edges)[0] / len(reference)
    a = np.histogram(current, edges)[0] / len(current)
    e, a = np.clip(e, EPS, None), np.clip(a, EPS, None)
    return float(np.sum((a - e) * np.log(a / e)))


def ks(reference, current) -> float:
    """Kolmogorov-Smirnov statistic D = max |F_ref(x) - F_cur(x)| over all observed x."""
    reference, current = np.sort(_clean(reference)), np.sort(_clean(current))
    if not len(reference) or not len(current):
        return float("nan")
    grid = np.concatenate([reference, current])
    f_ref = np.searchsorted(reference, grid, side="right") / len(reference)
    f_cur = np.searchsorted(current, grid, side="right") / len(current)
    return float(np.max(np.abs(f_ref - f_cur)))


def classify(value: float) -> str:
    """Rule-of-thumb PSI bands from the brief."""
    if np.isnan(value):
        return "no_data"
    if value < PSI_MODERATE:
        return "stable"
    return "moderate" if value <= PSI_MAJOR else "major"


def error_drift(recent_wape: float | None, reference_wape: float | None) -> dict:
    """Concept drift: the model's recent error against its own earlier error."""
    if recent_wape is None or reference_wape is None or reference_wape <= 0:
        return {"ratio": None, "status": "no_data"}
    ratio = recent_wape / reference_wape
    return {"ratio": round(ratio, 3), "status": "drift" if ratio > ERROR_DRIFT_RATIO else "stable"}


def label_drift(recent: tuple[int, int], reference: tuple[int, int]) -> dict:
    """Prior drift: share of inspections that confirmed a problem. Each tuple is (confirmed, inspected)."""
    (rc, rn), (fc, fn) = recent, reference
    if rn < MIN_LABELS or fn < MIN_LABELS:
        return {"recent_rate": rc / rn if rn else None, "reference_rate": fc / fn if fn else None,
                "change": None, "status": "no_data"}
    r, f = rc / rn, fc / fn
    return {"recent_rate": round(r, 3), "reference_rate": round(f, 3), "change": round(r - f, 3),
            "status": "drift" if abs(r - f) > LABEL_DRIFT_POINTS else "stable"}
