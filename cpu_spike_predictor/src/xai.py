"""
xai.py — Enterprise AIOps Explainable AI (XAI) & Root Cause Analysis (RCA) Engine
==================================================================================
Industrial-grade XAI engine featuring:
  1. APPROXIMATE additive attribution: importance-weighted deviation of each
     feature from baseline (phi_i ~ deviation_i * feature_importance_i, rescaled
     to the observed probability delta). This is NOT exact TreeSHAP — exact
     Shapley values are produced only by src.advisor.copilot.attributions()
     when shap.TreeExplainer is available. f(x) ≈ Base + Sum(phi_i)
  2. Multi-tier Root Cause Analysis (Primary, Secondary, Trigger Event)
  3. Actionable SRE Remediation Runbook Playbook (Step-by-step resolution)
  4. Enterprise PagerDuty / ServiceNow Incident Ticket Payload Generator

Feature source: Component 2 CPU/Queue features ONLY.
Component 3 memory signals are NOT training features and are used only for decision context.
"""

import numpy as np
import pandas as pd
from typing import Dict, Any, List

from src.model import COMP2_CPU_FEATURE_COLS

# Human-friendly labels for each telemetry metric
FEATURE_DISPLAY_NAMES = {
    "cpu_percent": "Current CPU Utilization %",
    "cpu_velocity": "CPU Velocity (Rate of Change)",
    "cpu_trend_5min": "5-Minute CPU Trend",
    "cpu_trend_10min": "10-Minute CPU Trend",
    "in_flight_queue": "In-Flight Queue Depth",
    "incoming_rate": "Incoming Request Rate",
    "processing_rate": "Processing Throughput Rate",
    "queue_growth_rate": "Queue Growth Rate",
    "queue_pressure_index": "Queue Pressure Build-Up Index",
    "overload_flag": "Overload Condition Flag",
}

N_FEATURES = len(COMP2_CPU_FEATURE_COLS)

# Operational baseline norms and scaling factors for computing feature deviations
# Index ordering corresponds strictly to COMP2_CPU_FEATURE_COLS
BASELINE_VALUES = np.array([25.0, 0.0, 0.0, 0.0, 10.0, 150.0, 150.0, 0.0, 1.0, 0.0])
SCALE_VALUES    = np.array([75.0, 20.0, 30.0, 50.0, 100.0, 150.0, 150.0, 20.0, 50.0, 1.0])


def compute_shapley_values(
    model: Any,
    input_df: pd.DataFrame,
    feature_cols: List[str]
) -> tuple[float, Dict[str, float], Dict[str, float]]:
    """
    Computes approximate Shapley Additive Values (phi_i) and contribution percentages
    for the 10 Component 2 CPU/Queue telemetry features.

    Function Purpose:
      - Provides a lightweight, sub-millisecond additive feature attribution method:
          f(x) = Base_Value + Sum(phi_i)
      - Computes feature deviation from nominal baseline operating conditions:
          deviation_i = max(0, (value_i - baseline_i) / scale_i)
      - Weights each deviation by the model's global Gini feature importance:
          raw_weight_i = deviation_i * importance_i
      - Rescales weighted deviations so their sum equals the net predicted probability
        above baseline:
          phi_i = (raw_weight_i / sum_weights) * (predicted_prob - base_prob)
      - Translates phi values into percentage contributions [0% to 100%] for intuitive
        operator dashboards and Root Cause Analysis (RCA).

    Parameters:
      model (Any): Fitted machine learning classifier (RandomForestClassifier or None).
      input_df (pd.DataFrame): Telemetry record containing current metric values.
      feature_cols (List[str]): List of active feature names (COMP2_CPU_FEATURE_COLS).

    Returns:
      tuple[float, Dict[str, float], Dict[str, float]]:
        - base_val (float): Expected baseline failure probability under nominal conditions (~0.0174).
        - phi_dict (Dict[str, float]): Map of feature names to their additive delta (phi_i).
        - attr_dict (Dict[str, float]): Map of feature names to their percentage contribution (summing to 100%).
    """
    # 1. Fallback if model is not loaded: return baseline uniform values
    if model is None:
        base_val = 0.0174
        phi = {col: 0.0 for col in feature_cols}
        percentages = {col: 100.0 / len(feature_cols) for col in feature_cols}
        return base_val, phi, percentages

    base_val = 0.0174

    # 2. Extract global Gini feature importances from model trees
    try:
        model_importances = model.feature_importances_
        n_imp = min(len(model_importances), len(feature_cols))
        base_importances = np.zeros(len(feature_cols))
        base_importances[:n_imp] = model_importances[:n_imp]
        if base_importances.sum() == 0:
            base_importances = np.ones(len(feature_cols)) / len(feature_cols)
    except Exception:
        base_importances = np.ones(len(feature_cols)) / len(feature_cols)

    # 3. Read current raw telemetry values from input dataframe
    raw_vals = np.zeros(len(feature_cols))
    for i, col in enumerate(feature_cols):
        if col in input_df.columns:
            val = input_df[col].iloc[0]
            raw_vals[i] = float(val) if pd.notna(val) else 0.0

    # 4. Compute normalized positive deviation from baseline for each feature
    deviations = np.maximum(0.0, (raw_vals - BASELINE_VALUES) / SCALE_VALUES)

    # 5. Obtain predicted failure probability from the model
    try:
        X_in = input_df[feature_cols] if all(c in input_df.columns for c in feature_cols) else input_df
        prob = float(model.predict_proba(X_in)[0, 1])
    except Exception:
        prob = 0.5

    # 6. Allocate probability delta (prob - base_val) proportionally to weighted deviations
    delta_p = max(0.0, prob - base_val)
    raw_weights = deviations * base_importances
    sum_weights = np.sum(raw_weights)

    if sum_weights > 0:
        phi_values = (raw_weights / sum_weights) * delta_p
        attributions = (raw_weights / sum_weights) * 100.0
    else:
        # If all features are at baseline, distribute evenly
        phi_values = np.zeros(len(feature_cols))
        attributions = np.ones(len(feature_cols)) * (100.0 / len(feature_cols))

    phi_dict = {col: round(float(v), 4) for col, v in zip(feature_cols, phi_values)}
    attr_dict = {col: round(float(v), 1) for col, v in zip(feature_cols, attributions)}
    return base_val, phi_dict, attr_dict


def generate_enterprise_rca_report(
    service_name: str,
    cpu_failure_prob: float,
    memory_leak_prob: float,
    input_df: pd.DataFrame = None, # type: ignore
    model: Any = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Generates a comprehensive Enterprise Root Cause Analysis (RCA) and SRE Incident Report.

    Function Purpose:
      - Identifies the primary and secondary root-cause telemetry signals using additive feature attributions.
      - Classifies operational severity (CRITICAL, WARNING, NOMINAL) and calculates the estimated impact radius.
      - Synthesizes a human-readable RCA narrative diagnosing the exact bottleneck
        (e.g., sudden CPU velocity acceleration, resource exhaustion, or queuing back-pressure).
      - Generates an actionable, step-by-step SRE remediation runbook with specific CLI commands
        (e.g., thread dumping, Envoy rate-limiting, pod draining, kubectl scaling).
      - Packages an enterprise incident ticket payload ready for automated dispatch to
        PagerDuty or ServiceNow.

    Parameters:
      service_name (str): Identifier of the affected microservice.
      cpu_failure_prob (float): Model-predicted CPU failure probability [0.0, 1.0].
      memory_leak_prob (float): Memory leak probability score [0.0, 1.0].
      input_df (pd.DataFrame, optional): Current telemetry record.
      model (Any, optional): Pre-trained model used to derive feature attributions.
      **kwargs: Additional optional arguments (such as input_array fallback).

    Returns:
      Dict[str, Any]: Structured RCA and Incident payload including severity, primary root cause,
                      Shapley phi values, feature contribution percentages, narrative, runbook steps,
                      and ticket payload.
    """
    feature_cols = COMP2_CPU_FEATURE_COLS

    # 1. Format input DataFrame if passed as raw array or None
    if input_df is None:
        if "input_array" in kwargs:
            arr = kwargs["input_array"]
            if hasattr(arr, 'shape') and arr.ndim > 0:
                n = min(arr.shape[1] if arr.ndim > 1 else arr.size, len(feature_cols))
                input_df = pd.DataFrame(
                    arr.reshape(1, -1)[:, :n],
                    columns=feature_cols[:n]
                )
            else:
                input_df = pd.DataFrame([np.zeros(len(feature_cols))], columns=feature_cols)
        else:
            input_df = pd.DataFrame([np.zeros(len(feature_cols))], columns=feature_cols)

    # 2. Compute feature contributions and Shapley values
    base_val, phi_dict, attributions = compute_shapley_values(model, input_df, feature_cols)

    # 3. Identify top contributing root cause features
    sorted_features = sorted(attributions.items(), key=lambda x: x[1], reverse=True)
    primary_feat, primary_pct = sorted_features[0]
    secondary_feat, secondary_pct = sorted_features[1]

    primary_display = FEATURE_DISPLAY_NAMES.get(primary_feat, primary_feat)
    secondary_display = FEATURE_DISPLAY_NAMES.get(secondary_feat, secondary_feat)

    # 4. Classify Incident Severity and Impact Radius
    if cpu_failure_prob >= 0.8 or (cpu_failure_prob >= 0.6 and memory_leak_prob >= 0.6):
        severity = "CRITICAL"
        impact_radius = "HIGH (Service Outage Imminent)"
    elif cpu_failure_prob >= 0.6 or memory_leak_prob >= 0.6:
        severity = "WARNING"
        impact_radius = "MODERATE (Latency Degradation / Pod Instability)"
    else:
        severity = "NOMINAL"
        impact_radius = "NONE (Metrics within SLA)"

    # 5. Extract raw telemetry values for narrative construction
    try:
        raw_cpu_pct = float(input_df["cpu_percent"].iloc[0]) if "cpu_percent" in input_df.columns else 0.0
        raw_cpu_vel = float(input_df["cpu_velocity"].iloc[0]) if "cpu_velocity" in input_df.columns else 0.0
        raw_qpres = float(input_df["queue_pressure_index"].iloc[0]) if "queue_pressure_index" in input_df.columns else 0.0
        raw_overload = int(input_df["overload_flag"].iloc[0]) if "overload_flag" in input_df.columns else 0
    except Exception:
        raw_cpu_pct, raw_cpu_vel, raw_qpres, raw_overload = 0.0, 0.0, 0.0, 0

    # 6. Synthesize Root Cause Analysis Narrative based on telemetry signatures
    if primary_feat in ("cpu_trend_5min", "cpu_trend_10min", "cpu_velocity") and primary_pct > 30:
        rca_summary = (
            f"HIGH CPU VELOCITY DETECTED: Service '{service_name}' CPU is accelerating rapidly "
            f"({raw_cpu_vel:+.1f}% change, primary: '{primary_display}' at {primary_pct}% attribution). "
            f"Shapley phi_{primary_feat[:3]} = +{phi_dict.get(primary_feat, 0):.4f}. "
            f"Memory context probability: {memory_leak_prob*100:.1f}%."
        )
    elif primary_feat == "cpu_percent" and raw_cpu_pct > 75:
        rca_summary = (
            f"CPU RESOURCE EXHAUSTION: CPU utilization pegged at {raw_cpu_pct:.1f}%. "
            f"Primary bottleneck: '{primary_display}' ({primary_pct}% attribution). "
            f"Overload flag={raw_overload}. Secondary factor: '{secondary_display}' ({secondary_pct}%)."
        )
    elif primary_feat in ("queue_pressure_index", "in_flight_queue", "queue_growth_rate") and (raw_qpres > 5 or primary_pct > 30):
        rca_summary = (
            f"QUEUE BACK-UP DETECTED: Processing queue is building in '{service_name}'. "
            f"Pressure Index={raw_qpres:.1f}, driven by '{primary_display}' ({primary_pct}% attribution). "
            f"Inflow > Processing rate. CPU={raw_cpu_pct:.1f}%."
        )
    elif raw_overload == 1:
        rca_summary = (
            f"OVERLOAD CONDITION ACTIVE: Component 2 overload_flag=1. "
            f"Primary: '{primary_display}' ({primary_pct}%), Secondary: '{secondary_display}' ({secondary_pct}%). "
            f"Immediate load shedding recommended."
        )
    elif cpu_failure_prob < 0.4 and memory_leak_prob < 0.4:
        rca_summary = (
            f"NORMAL OPERATIONAL PARAMETERS: Service '{service_name}' CPU metrics stable. "
            f"CPU={raw_cpu_pct:.1f}%, Top contributor '{primary_display}' ({primary_pct}%) within baseline."
        )
    else:
        rca_summary = (
            f"ELEVATED RISK MONITORED: Service '{service_name}' CPU failure prob={cpu_failure_prob*100:.1f}%, "
            f"Memory prob={memory_leak_prob*100:.1f}%. Primary signal: '{primary_display}' ({primary_pct}%). "
            f"Continue monitoring, no immediate action required unless conditions worsen."
        )

    # 7. Formulate Tailored SRE Runbook Playbook Steps
    runbook_steps = []
    if severity == "CRITICAL":
        runbook_steps = [
            f"Step 1 [Pre-Kill Diagnosis]: Capture thread dump -> jcmd $(pgrep -f {service_name}) Thread.print -l > /tmp/threads.txt",
            f"Step 2 [Traffic Isolation]: Drain 50% ingress -> envoy-cli rate-limit set --service={service_name} --drop-ratio=0.50",
            f"Step 3 [Self-Healing Action]: Graceful rolling restart -> kubectl rollout restart deployment/{service_name}",
            f"Step 4 [Verification]: Confirm readiness -> kubectl rollout status deployment/{service_name} --timeout=60s",
            f"Step 5 [Root-Cause Follow-up]: Inspect queue back-pressure -> {service_name} queue_pressure post-recovery"
        ]
    elif severity == "WARNING":
        if memory_leak_prob >= 0.6:
            runbook_steps = [
                f"Step 1 [Heap/GC Analysis]: Inspect GC pauses -> kubectl logs deployment/{service_name} --tail=100 | grep GC",
                f"Step 2 [Proactive Healing]: Replace pod -> kubectl delete pod -l app={service_name} --grace-period=30"
            ]
        else:
            runbook_steps = [
                f"Step 1 [Load Relief]: Shed 25% non-critical traffic -> envoy-cli rate-limit set --service={service_name} --drop-ratio=0.25",
                f"Step 2 [Capacity Scale]: Horizontal scale-out -> kubectl scale deployment/{service_name} --replicas=+2",
                f"Step 3 [Queue Drain]: Monitor in_flight_queue and queue_pressure_index until below threshold"
            ]
    else:
        runbook_steps = ["No action required. CPU and queue metrics are healthy."]

    # 8. Generate Incident Ticket Payload (PagerDuty / ServiceNow Schema)
    try:
        first_raw = abs(float(input_df.iloc[0, 0])) if len(input_df.columns) > 0 else 0.0
    except Exception:
        first_raw = 0.0

    incident_ticket = {
        "ticket_id": f"INC-C4-{hash(service_name + str(int(first_raw))) % 1000000:06d}",
        "service_name": service_name,
        "severity": severity,
        "impact_radius": impact_radius,
        "cpu_failure_probability": f"{cpu_failure_prob*100:.1f}%",
        "memory_context_probability": f"{memory_leak_prob*100:.1f}%",
        "primary_root_cause": f"{primary_display} ({primary_pct}% Shapley Attribution)",
        "secondary_root_cause": f"{secondary_display} ({secondary_pct}% Shapley Attribution)",
        "top_3_cpu_features_by_importance": [
            {FEATURE_DISPLAY_NAMES.get(f, f): f"{p:.1f}%"} for f, p in sorted_features[:3]
        ],
        "summary": rca_summary,
        "recommended_runbook_steps": runbook_steps
    }

    # 9. Return complete RCA synthesis dictionary
    return {
        "service_name": service_name,
        "severity": severity,
        "impact_radius": impact_radius,
        "attribution_method": "approximate",
        "shapley_base_value": base_val,
        "shapley_phi_values": phi_dict,
        "feature_contributions": attributions,
        "primary_root_cause": primary_display,
        "primary_contribution_pct": primary_pct,
        "rca_narrative": rca_summary,
        "sre_runbook_steps": runbook_steps,
        "incident_ticket_payload": incident_ticket
    }
