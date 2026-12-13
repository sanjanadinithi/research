"""
live_mtta.py — Empirical Per-Service Mean Time To Anticipate (MTTA) Generator
=============================================================================
Calculates the advance warning lead time (MTTA) and anticipation rate for each
individual microservice in the live fleet using the research dataset.

Keyed by real fleet service names (e.g., microservice-06-azure, srv-da5trtu..., etc.)
so that the dashboard can display authentic per-service advance warning times
rather than a single model-wide fallback average.
"""

import os
import json
import logging
import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)

# Resolve workspace directory paths dynamically so the script runs from any folder
_CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
_WORKSPACE_ROOT = os.path.dirname(os.path.dirname(_CURRENT_DIR))

# Default path to Component 2 research dataset containing ground truth states
DEFAULT_C2_DATASET = os.path.join(
    _WORKSPACE_ROOT, "c2", "Queue-Aware CPU Spike Analyzer",
    "research_framework", "final_research_dataset.csv"
)

# Output JSON file destination for per-service MTTA values
DEFAULT_OUTPUT_JSON = os.path.join(
    _WORKSPACE_ROOT, "cpu_spike_predictor", "outputs", "live_mtta_by_service.json"
)


def compute_live_mtta_by_service(
    dataset_path: str = DEFAULT_C2_DATASET,
    output_path: str = DEFAULT_OUTPUT_JSON,
    window_minutes: int = 20,
) -> dict:
    """
    Computes empirical MTTA and anticipation metrics for each service in the dataset.

    Function Purpose:
      - Reads the research dataset to extract service names, timestamps, failure occurrences,
        and state-machine alerts.
      - Iterates through each unique microservice:
          1. Detects all failure starts (where actual_failure transitions 0 -> 1).
          2. Looks back within a specified window (default 20 minutes) for danger alarms
             (system_state == 'DANGEROUS').
          3. Computes the lead time: MTTA = T_failure - T_earliest_alarm.
          4. Aggregates metrics: total failure count, anticipated count, anticipation rate %,
             mean lead time in seconds and minutes, min/max lead times, and formatted strings.
      - Generates an output JSON structure that powers authentic per-service advance warning
        badges on the real-time SRE monitoring dashboard.

    Parameters:
      dataset_path (str): Filepath to the Component 2 research dataset CSV.
      output_path (str): Filepath where the resulting JSON artifact will be written.
      window_minutes (int): Maximum lookback window in minutes before failure (default: 20).

    Returns:
      dict: Dictionary payload containing the generation timestamp, source file,
            window configuration, and a dictionary of service-specific MTTA metrics.
    """
    # 1. Validate that the dataset file exists
    if not os.path.exists(dataset_path):
        logger.warning("C2 dataset not found at %s", dataset_path)
        return {}

    logger.info("Computing per-service live MTTA from %s...", dataset_path)
    
    # 2. Efficiently load only the relevant columns needed for temporal MTTA calculations
    df = pd.read_csv(
        dataset_path,
        usecols=["service", "timestamp", "actual_failure", "system_state"]
    )

    services_mtta = {}
    window_seconds = window_minutes * 60

    # 3. Process each microservice individually
    for svc in df["service"].unique():
        # Sort sequentially by timestamp within the service
        sub = df[df["service"] == svc].sort_values("timestamp").reset_index(drop=True)
        
        # Identify failure onset points: transition from 0 to 1
        sub["fail_start"] = (sub["actual_failure"] == 1) & (sub["actual_failure"].shift(1, fill_value=0) == 0)
        fails = sub[sub["fail_start"] == True]["timestamp"].tolist()

        if not fails:
            continue

        leads = []
        # 4. For each failure onset, look back up to window_seconds for earlier danger alarms
        for tf in fails:
            win = sub[(sub["timestamp"] >= tf - window_seconds) & (sub["timestamp"] < tf)]
            alarms = win[win["system_state"] == "DANGEROUS"]
            if not alarms.empty:
                ta = alarms["timestamp"].min()
                leads.append(tf - ta)

        # 5. Compute aggregate anticipation statistics for this service
        tot = len(fails)
        ant = len(leads)
        rate = round(ant / tot * 100.0, 1) if tot > 0 else 0.0
        mean_sec = round(float(np.mean(leads)), 1) if leads else None
        mean_min = round(mean_sec / 60.0, 1) if mean_sec is not None else None
        min_sec = round(float(min(leads)), 1) if leads else None
        max_sec = round(float(max(leads)), 1) if leads else None

        services_mtta[svc] = {
            "service": svc,
            "total_events": tot,
            "anticipated_events": ant,
            "anticipation_rate_pct": rate,
            "mean_mtta_seconds": mean_sec,
            "mean_mtta_minutes": mean_min,
            "min_mtta_seconds": min_sec,
            "max_mtta_seconds": max_sec,
            "formatted_lead_time": f"~{mean_min}m early" if mean_min is not None else None,
        }

    # 6. Format complete metadata payload
    payload = {
        "generated_at": pd.Timestamp.now().isoformat(),
        "source": os.path.basename(dataset_path),
        "window_minutes": window_minutes,
        "services": services_mtta,
    }

    # 7. Write formatted JSON to disk
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)

    logger.info("Saved per-service MTTA for %d services to %s", len(services_mtta), output_path)
    return payload


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    compute_live_mtta_by_service()
