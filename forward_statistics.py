"""Fixed-decision inference on equally weighted, non-overlapping weekly means.

The t interval assumes independent, approximately normal weekly differences.
It is not a sequential test, proof of causation, or a guarantee against false positives.
"""
from __future__ import annotations

import math
import numpy as np
from scipy.stats import t


def alpha_for_attempt(attempt: int) -> float:
    # Sum over every crypto behavior test, including stopped/calibration versions,
    # is at most .05. Renaming a question or switching BTC/ETH cannot reset it.
    if attempt < 1:
        raise ValueError('Attempt numbers begin at one')
    return .05 / (attempt * (attempt + 1))


def interval(values, alpha):
    values = np.asarray(values, dtype=float)
    if len(values) < 12 or not np.isfinite(values).all():
        return None
    deviation = float(values.std(ddof=1))
    if deviation <= 1e-12:
        return None  # Identical observations cannot establish estimated uncertainty.
    half = float(t.isf(alpha / 2, len(values)-1)) * deviation / math.sqrt(len(values))
    return [float(values.mean()-half), float(values.mean()+half)]


def required_weeks(deviation, useful, alpha):
    """Precision planning: target half-width is half the useful difference.

    This is an estimate from pilot variation, not a promise of statistical power.
    A 50% SD allowance is applied by the caller because pilot noise is uncertain.
    """
    for n in range(12, 1041):
        if float(t.isf(alpha/2, n-1))*deviation/math.sqrt(n) <= useful/2:
            return n
    return None
