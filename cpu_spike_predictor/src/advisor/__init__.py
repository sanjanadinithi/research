"""
Sentinel AIOps — Decision Advisor package
=========================================

An advanced, operator-facing decision layer that sits ON TOP of the existing
Component 4 Balanced-Random-Forest + dual-threshold gating engine. It never
replaces the guaranteed fallback path; it only *recommends*.

Modules
-------
forecast    Time-to-failure regression (XGBoost quantile / sklearn fallback).
calibration In-fold isotonic calibration + ECE/Brier + split conformal bands.
policy      Cost-sensitive action recommender + off-policy evaluation.
prioritise  Fleet urgency ranking + cascade (correlated-alert) grouping.
drift       Per-service data/concept drift (PSI/KS + ADWIN/Page-Hinkley).
copilot     Deterministic <=60-word decision brief + real TreeExplainer.
feedback    Append-only, atomic operator-decision log (CheckpointManager style).

CLEAN-BOUNDARY RULE
-------------------
Component 3 memory outputs (P(Mem), alerts, labels) must NEVER enter a model
training feature vector. Every module here routes its feature list through
:func:`assert_no_memory_leakage`, and a dedicated pytest enforces it.
"""

from __future__ import annotations

import re

# The ten Component 2 CPU/queue signals — the ONLY raw inputs allowed into the
# temporal forecaster. Kept here so forecast/policy/drift share one source.
COMP2_CPU_FEATURE_COLS = [
    "cpu_percent",
    "cpu_velocity",
    "cpu_trend_5min",
    "cpu_trend_10min",
    "in_flight_queue",
    "incoming_rate",
    "processing_rate",
    "queue_growth_rate",
    "queue_pressure_index",
    "overload_flag",
]

RANDOM_STATE = 42

# Anything matching these patterns is a Component 3 / memory-derived column and
# is forbidden inside a training feature vector.
_MEMORY_LEAK_PATTERN = re.compile(
    r"(mem|memory|leak|ram|pred_label|oom|heap|gc_)", re.IGNORECASE
)


def is_memory_derived(column: str) -> bool:
    """
    Checks whether a given column name corresponds to a Component 3 memory signal.

    Function Purpose:
      - Uses regex pattern matching to detect memory-related terms (e.g. 'mem', 'memory',
        'leak', 'ram', 'pred_label', 'oom', 'heap', 'gc_').
      - Serves as the primary heuristic filter for clean boundary verification.

    Parameters:
      column (str): The column name to inspect.

    Returns:
      bool: True if the column name matches memory patterns, False otherwise.
    """
    return bool(_MEMORY_LEAK_PATTERN.search(str(column)))


def assert_no_memory_leakage(feature_cols) -> None:
    """
    Enforces the clean architectural boundary guard across all Decision Advisor models.

    Function Purpose:
      - Iterates through the provided feature list and checks each column against `is_memory_derived`.
      - Raises a ValueError if any Component 3 memory columns are detected in the training vector.
      - Guarantees that the CPU spike forecaster and decision models never train on memory features,
        preventing data leakage and coupling between Component 2 and Component 3 subsystems.

    Parameters:
      feature_cols (Iterable[str]): A list or sequence of feature column names.

    Raises:
      ValueError: If any memory-derived feature columns are detected.
    """
    offending = [str(c) for c in feature_cols if is_memory_derived(c)]
    if offending:
        raise ValueError(
            "Clean-boundary violation: memory-derived column(s) reached the "
            f"model input: {offending}. Component 3 outputs must never enter "
            "the Component 4 training feature vector."
        )


def allowed_comp2_only(feature_cols) -> list[str]:
    """
    Filters and verifies a list of feature columns, ensuring only pure Component 2 metrics remain.

    Function Purpose:
      - Runs `assert_no_memory_leakage` to guarantee no memory leakage exists.
      - Returns a list containing only non-memory feature names.

    Parameters:
      feature_cols (Iterable[str]): Feature column names to validate.

    Returns:
      list[str]: Filtered list of allowed Component 2 feature column names.
    """
    assert_no_memory_leakage(feature_cols)
    return [c for c in feature_cols if not is_memory_derived(c)]
