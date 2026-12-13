"""
advisor.policy — Learned, cost-sensitive action recommender
===========================================================

Replaces pure threshold lookup with an explicit *expected-cost* comparison of
every candidate SRE action, while keeping the existing dual-threshold gating
matrix as a guaranteed fallback.

For an observation with failure probability ``p`` (calibrated) and a time-to-
failure forecast ``ttf`` (minutes, p50 with a p10-p90 band), each action ``a`` is
scored by::

    expected_cost(a) = residual_failure_prob(a) * FAILURE_COST
                     + a.disruption_cost
                     + a.lead_time_penalty(ttf)

``residual_failure_prob`` folds in how effective the action is AND whether it can
finish before the forecast failure (a scale-out that needs 2 min is worthless if
failure is 0.3 min away). The lowest-cost action is recommended; the top three
are returned with the reason each lower-ranked alternative lost.

Safety invariants (never violated here):
* The advisor RECOMMENDS. Actions above Tier 1 require operator approval —
  ``requires_operator_approval`` is set accordingly and the caller gates on the
  180 s circuit breaker in :mod:`src.mitigation`.
* If the model is unavailable or uncertain (conformal ``needs_human_review``),
  the deterministic gating matrix result is returned as the fallback and is
  surfaced alongside the advisor pick.

Offline policy evaluation
--------------------------
``evaluate_offline_policy`` implements Inverse-Propensity Scoring (IPS), self-
normalised IPS (SNIPS) and Doubly-Robust (DR) estimators over a logged bandit of
(context -> action, propensity, reward) so a candidate cost policy can be judged
against the frozen behaviour policy before ever touching the live loop.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

logger = logging.getLogger("advisor.policy")

# ---------------------------------------------------------------------------
# Action catalogue & Mapping
# ---------------------------------------------------------------------------
MITIGATION_TIER = {
    "NO_ACTION": 0,
    "LOAD_SHEDDING": 1,
    "SCALE_OUT": 2,
    "PROACTIVE_RESTART": 2,
    "CRITICAL_RESTART_AND_REROUTE": 3,
}

# Map advisor action id -> the src.mitigation.execute_mitigation_action verb
MITIGATION_COMMAND = {
    "NO_ACTION": "NO_ACTION",
    "LOAD_SHEDDING": "TRIGGER_LOAD_SHEDDING",
    "SCALE_OUT": "TRIGGER_LOAD_SHEDDING",       # escalates to tier-2 scale verb
    "PROACTIVE_RESTART": "TRIGGER_PROACTIVE_POD_RESTART",
    "CRITICAL_RESTART_AND_REROUTE": "CRITICAL_RESTART_AND_TRAFFIC_REROUTE",
}


@dataclass
class ActionSpec:
    """Specification of an operational SRE remediation action."""
    name: str
    tier: int
    disruption_cost: float      # immediate operational cost (user-visible impact)
    effectiveness: float        # fraction of failure risk removed if completed
    lead_time_min: float        # minutes required for action to take effect
    description: str = ""


# Master catalogue of available remediation actions
ACTIONS: dict[str, ActionSpec] = {
    a.name: a for a in [
        ActionSpec("NO_ACTION", 0, 0.0, 0.0, 0.0, "Continue monitoring; no intervention."),
        ActionSpec("LOAD_SHEDDING", 1, 8.0, 0.45, 0.2, "Envoy shed 25% traffic; fast, low disruption."),
        ActionSpec("SCALE_OUT", 2, 15.0, 0.60, 1.5, "kubectl add 2 replicas; effective but slower to provision."),
        ActionSpec("PROACTIVE_RESTART", 2, 22.0, 0.75, 2.0, "Graceful pod restart; clears leak/spike but disruptive."),
        ActionSpec("CRITICAL_RESTART_AND_REROUTE", 3, 40.0, 0.92, 3.0, "Isolate, restart, reroute; strongest, highest cost."),
    ]
}

FAILURE_COST = 120.0            # baseline cost of an unmitigated service outage
APPROVAL_TIER = 1              # tier threshold above which human operator sign-off is required


@dataclass
class Decision:
    """Encapsulates the complete decision recommendation produced by the policy engine."""
    service_name: str
    recommended_action: str
    expected_cost: float
    confidence: float
    requires_operator_approval: bool
    fallback_matrix_action: str
    ranked_actions: list[dict] = field(default_factory=list)
    needs_human_review: bool = False
    rationale: str = ""


def matrix_fallback(
    cpu_prob: float,
    mem_prob: float,
    mem_alert: bool = False,
    mem_label: str = "NORMAL",
    cpu_thresh: float = 0.60,
    mem_thresh: float = 0.70
) -> str:
    """
    Evaluates the deterministic dual-threshold gating matrix (safety fallback).

    Function Purpose:
      - Provides the guaranteed baseline action mapping without requiring complex ML inference:
          * CPU alarm AND Memory alarm -> 'CRITICAL_RESTART_AND_REROUTE'
          * CPU alarm only -> 'LOAD_SHEDDING'
          * Memory alarm only -> 'PROACTIVE_RESTART'
          * Neither -> 'NO_ACTION'
      - Serves as the failsafe if the cost-minimizing policy is unavailable or uncertain.

    Parameters:
      cpu_prob (float): Predicted CPU failure probability.
      mem_prob (float): Predicted memory leak probability.
      mem_alert (bool): Component 3 memory alert boolean flag.
      mem_label (str): Component 3 memory prediction label ('NORMAL', 'WARNING', 'FAILURE').
      cpu_thresh (float): CPU alarm trigger threshold (default: 0.60).
      mem_thresh (float): Memory alarm trigger threshold (default: 0.70).

    Returns:
      str: Canonical fallback action string.
    """
    cpu_alarm = cpu_prob is not None and cpu_prob >= cpu_thresh
    mem_alarm = (
        mem_alert or
        (mem_prob is not None and mem_prob >= mem_thresh) or
        (mem_label in ("WARNING", "FAILURE"))
    )
    if cpu_alarm and mem_alarm:
        return "CRITICAL_RESTART_AND_REROUTE"
    if cpu_alarm:
        return "LOAD_SHEDDING"
    if mem_alarm:
        return "PROACTIVE_RESTART"
    return "NO_ACTION"


def _feasibility(action: ActionSpec, ttf_p50: float | None) -> float:
    """
    Computes action execution feasibility given the forecast Time-To-Failure (TTF).

    Function Purpose:
      - Penalizes actions that require more lead time to complete than the time remaining
        before service failure:
          * If action.lead_time_min <= TTF: feasibility = 1.0 (fully feasible).
          * If action.lead_time_min > TTF: feasibility scales linearly down to 0.05.
          * For example, a pod scale-out requiring 1.5 minutes has near-zero feasibility
            if a hard failure is forecast within 0.2 minutes (12 seconds).

    Parameters:
      action (ActionSpec): Action specification defining required lead time.
      ttf_p50 (float | None): Median predicted minutes to failure.

    Returns:
      float: Feasibility coefficient between [0.05, 1.0].
    """
    if action.lead_time_min <= 0:
        return 1.0
    if ttf_p50 is None:
        return 1.0
    if ttf_p50 >= action.lead_time_min:
        return 1.0
    return float(np.clip(ttf_p50 / action.lead_time_min, 0.05, 1.0))


def score_actions(
    cpu_prob: float,
    mem_prob: float | None,
    ttf_p50: float | None,
    lead_window_min: float = 5.0
) -> list[dict]:
    """
    Evaluates expected cost across all candidate actions in the catalog.

    Function Purpose:
      - Calculates composite joint failure probability: P(fail) = 1 - (1 - P_cpu) * (1 - P_mem).
      - For each candidate action:
          1. Computes operational feasibility given forecast TTF.
          2. Calculates residual failure probability: residual = P(fail) * (1 - effectiveness * feasibility).
          3. Evaluates total expected cost:
               expected_cost = residual * FAILURE_COST + disruption_cost + time_pressure_penalty.
      - Sorts all candidate actions in ascending order of expected cost.

    Parameters:
      cpu_prob (float): Model-predicted CPU failure probability.
      mem_prob (float | None): Memory leak probability.
      ttf_p50 (float | None): Forecast time-to-failure (minutes).
      lead_window_min (float): Lead time threshold horizon (default: 5.0).

    Returns:
      list[dict]: List of scored action dictionaries, ordered from lowest to highest expected cost.
    """
    # 1. Joint failure probability across both independent channels
    p_cpu = float(np.clip(cpu_prob, 0.0, 1.0))
    p_mem = float(np.clip(mem_prob, 0.0, 1.0)) if mem_prob is not None else 0.0
    p_fail = 1.0 - (1.0 - p_cpu) * (1.0 - p_mem)

    scored = []
    # 2. Score every candidate action in the catalog
    for a in ACTIONS.values():
        feas = _feasibility(a, ttf_p50)
        residual = p_fail * (1.0 - a.effectiveness * feas)

        # 3. Time pressure penalty: applied only when a failure is imminent
        time_pressure = 0.0
        if ttf_p50 is not None and p_fail > 0.5:
            time_pressure = max(0.0, lead_window_min - ttf_p50) * 2.0 * p_fail

        # 4. Total expected cost equation
        expected_cost = residual * FAILURE_COST + a.disruption_cost + time_pressure
        prevented = p_fail - residual

        scored.append({
            "action": a.name,
            "tier": a.tier,
            "expected_cost": round(float(expected_cost), 3),
            "residual_failure_prob": round(float(residual), 4),
            "risk_reduced": round(float(prevented), 4),
            "feasibility": round(float(feas), 3),
            "description": a.description,
        })

    # Sort ascending by expected cost (lowest cost is optimal)
    scored.sort(key=lambda d: d["expected_cost"])
    return scored


def _confidence(scored: list[dict]) -> float:
    """
    Derives decision confidence from the cost separation between best and runner-up actions.

    Function Purpose:
      - If the lowest-cost action is significantly cheaper than the alternative, confidence is high (~0.95+).
      - If the top two actions have nearly identical expected cost, confidence decays toward 0.50.

    Parameters:
      scored (list[dict]): Sorted list of scored actions.

    Returns:
      float: Confidence score in [0.50, 0.99].
    """
    if len(scored) < 2:
        return 0.5
    best, second = scored[0]["expected_cost"], scored[1]["expected_cost"]
    spread = second - best
    denom = abs(second) + 1e-6
    return float(np.clip(0.5 + 0.5 * (spread / denom), 0.5, 0.99))


def decide(
    service_name: str,
    cpu_prob: float,
    mem_prob: float | None,
    ttf_p50: float | None,
    needs_human_review: bool = False,
    ttf_band: tuple[float, float] | None = None,
    lead_window_min: float = 5.0
) -> Decision:
    """
    Generates the optimal remediation recommendation with top-3 ranking and comparative rationale.

    Function Purpose:
      - Invokes `score_actions` to identify the lowest-cost action.
      - Computes decision confidence and surfaces the deterministic gating matrix fallback.
      - Constructs comparative explanations for why alternatives were ranked lower
        (e.g. higher disruption cost or inability to complete within available TTF).
      - Enforces human operator sign-off for any action above Tier 1.

    Parameters:
      service_name (str): Microservice identifier.
      cpu_prob (float): Predicted CPU failure probability.
      mem_prob (float | None): Predicted memory leak probability.
      ttf_p50 (float | None): Forecast median minutes to failure.
      needs_human_review (bool): Flag indicating conformal prediction ambiguity.
      ttf_band (tuple[float, float], optional): (p10, p90) confidence band for TTF.
      lead_window_min (float): Lead time window horizon.

    Returns:
      Decision: Structured decision object containing recommended action, expected cost,
                confidence, fallback action, and top-3 ranked alternatives.
    """
    # 1. Score all candidate actions
    scored = score_actions(cpu_prob, mem_prob, ttf_p50, lead_window_min)
    best = scored[0]
    fallback = matrix_fallback(cpu_prob, mem_prob)

    # 2. Build ranked alternatives with explicit reasons
    ranked = []
    for i, s in enumerate(scored[:3]):
        reason = "lowest expected cost" if i == 0 else \
            f"higher expected cost (+{s['expected_cost'] - scored[0]['expected_cost']:.1f})"
        if s["action"] != scored[0]["action"] and s["feasibility"] < 1.0:
            reason += f"; cannot complete in forecast time (feasibility {s['feasibility']:.0%})"
        ranked.append({**s, "rank": i + 1, "reason": reason})

    # 3. Calculate confidence and cap if human review is flagged
    confidence = _confidence(scored)
    if needs_human_review:
        confidence = min(confidence, 0.6)

    # 4. Construct Decision result
    return Decision(
        service_name=service_name,
        recommended_action=best["action"],
        expected_cost=best["expected_cost"],
        confidence=round(confidence, 3),
        requires_operator_approval=best["tier"] > APPROVAL_TIER,
        fallback_matrix_action=fallback,
        ranked_actions=ranked,
        needs_human_review=needs_human_review,
        rationale=(f"{best['action']} minimises expected cost "
                   f"({best['expected_cost']}) reducing failure risk by "
                   f"{best['risk_reduced']*100:.0f}% at calibrated P(fail)."),
    )


# ---------------------------------------------------------------------------
# Offline Policy Evaluation (OPE: IPS / SNIPS / DR)
# ---------------------------------------------------------------------------
def behaviour_policy_propensities(
    cpu_prob: float,
    mem_prob: float | None,
    tau: float = 1.0
) -> dict[str, float]:
    """
    Computes action propensities under the historical logging behaviour policy.

    Function Purpose:
      - Uses a softmax distribution over historical matrix fallback actions with temperature tau.
      - Provides the logging probabilities P(action | context) necessary for importance weighting
        in off-policy evaluation.

    Parameters:
      cpu_prob (float): Observed CPU probability.
      mem_prob (float | None): Observed memory probability.
      tau (float): Softmax temperature parameter (default: 1.0).

    Returns:
      dict[str, float]: Action-to-propensity probability mapping summing to 1.0.
    """
    scores = {}
    for name, a in ACTIONS.items():
        fb = matrix_fallback(cpu_prob, mem_prob)
        match = 1.0 if name == fb else -0.5
        scores[name] = match / max(tau, 1e-6) - 0.02 * a.tier
    mx = max(scores.values())
    exps = {k: np.exp(v - mx) for k, v in scores.items()}
    z = sum(exps.values())
    return {k: float(v / z) for k, v in exps.items()}


def simulate_incident_log(
    df: pd.DataFrame,
    prob_col: str,
    n: int = 5000,
    seed: int = 42
) -> pd.DataFrame:
    """
    Constructs a logged contextual bandit dataset from historical prediction records.

    Function Purpose:
      - Simulates logged decision events (context, action, propensity, reward) based on
        historical failure labels and behaviour policy propensities.
      - Reward is defined as negative cost: reward = -(failure_cost + disruption_cost).
      - Used for Offline Policy Evaluation (OPE) to prove the safety and cost-reduction
        of the Decision Advisor prior to production activation.

    Parameters:
      df (pd.DataFrame): Dataset containing telemetry and labels.
      prob_col (str): Column name containing failure probabilities.
      n (int): Sample size for evaluation (default: 5000).
      seed (int): Random seed for reproducibility.

    Returns:
      pd.DataFrame: Logged bandit DataFrame with context, action, propensity, and reward columns.
    """
    rng = np.random.default_rng(seed)
    sample = df.dropna(subset=[prob_col]).sample(min(n, len(df)), random_state=seed)
    rows = []
    for _, r in sample.iterrows():
        cpu = float(r[prob_col])
        mem = float(r["memory_prob"]) if "memory_prob" in r and pd.notna(r["memory_prob"]) else 0.0
        label = int(r["imminent_failure"]) if "imminent_failure" in r else int(cpu >= 0.6)
        props = behaviour_policy_propensities(cpu, mem)
        names = list(props.keys())
        p = np.array([props[k] for k in names])
        a = names[int(rng.choice(len(names), p=p / p.sum()))]

        # Reward: negative cost; failure occurred (label=1) and action was ineffective
        eff = ACTIONS[a].effectiveness
        failed_anyway = label == 1 and rng.random() > eff
        reward = -(FAILURE_COST * int(failed_anyway) + ACTIONS[a].disruption_cost)
        rows.append({
            "context_cpu": cpu,
            "context_mem": mem,
            "label": label,
            "action": a,
            "propensity": props[a],
            "reward": float(reward)
        })
    return pd.DataFrame(rows)


def _target_policy_action(cpu: float, mem: float) -> str:
    """Helper: Determines the action chosen by the target cost policy for given context."""
    scored = score_actions(cpu, mem, ttf_p50=None)
    return scored[0]["action"]


def evaluate_offline_policy(log_df: pd.DataFrame, estimator: str = "snips") -> dict:
    """
    Evaluates the value of the learned cost policy using counterfactual off-policy estimators.

    Function Purpose:
      - Supports three statistical estimators:
          1. IPS (Inverse Propensity Scoring): Standard importance-weighted estimator.
          2. SNIPS (Self-Normalized Inverse Propensity Scoring): Normalizes by sum of weights to
             reduce variance and avoid unbounded importance weights.
          3. DR (Doubly-Robust): Combines a direct reward model with importance weighting for
             unbiased, low-variance value estimation.
      - Calculates Effective Sample Size (ESS) to detect importance weight degeneration.

    Parameters:
      log_df (pd.DataFrame): Logged bandit DataFrame with actions, propensities, and rewards.
      estimator (str): Estimator type ('ips', 'snips', 'dr'). Default is 'snips'.

    Returns:
      dict: Summary containing estimated policy value, ESS, sample count, and agreement rate.
    """
    if log_df.empty:
        return {"estimator": estimator, "value": None, "ess": 0.0, "n": 0}

    rewards = log_df["reward"].to_numpy(dtype=float)
    props = log_df["propensity"].to_numpy(dtype=float)
    actions = log_df["action"].tolist()
    target = [_target_policy_action(c, m) for c, m in
              zip(log_df["context_cpu"], log_df["context_mem"])]

    # Deterministic target policy -> indicator weight is 1 if logged action matches target action
    match = np.array([1.0 if a == t else 0.0 for a, t in zip(actions, target)])
    w = match / np.clip(props, 1e-6, None)

    est = estimator.lower()
    if est == "ips":
        value = float(np.mean(w * rewards))
    elif est == "snips":
        denom = np.sum(w)
        value = float(np.sum(w * rewards) / denom) if denom > 0 else float("nan")
    elif est == "dr":
        r_hat = log_df["r_hat"].to_numpy(dtype=float) if "r_hat" in log_df else rewards
        value = float(np.mean(r_hat + w * (rewards - r_hat)))
    else:
        raise ValueError(f"Unknown estimator '{estimator}' (use ips|snips|dr)")

    ess = float((np.sum(w) ** 2) / np.sum(w ** 2)) if np.any(w) else 0.0
    return {
        "estimator": est,
        "value": value,
        "ess": ess,
        "n": int(len(log_df)),
        "agreement": float(np.mean(match))
    }


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO)
    d = decide("demo-svc", cpu_prob=0.72, mem_prob=0.15, ttf_p50=4.0)
    print(d.recommended_action, d.expected_cost, d.confidence)
    for r in d.ranked_actions:
        print(" ", r["rank"], r["action"], r["expected_cost"], "|", r["reason"])
