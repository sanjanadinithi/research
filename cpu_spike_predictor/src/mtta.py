"""
mtta.py — Mean Time To Anticipate (MTTA) Analysis Engine
========================================================
This module calculates empirical advance warning lead times (MTTA) and
detection anticipation rates across different alarming strategies.

Core Metric Definition:
  MTTA = T_failure - T_earliest_alarm (in seconds and minutes)
  Evaluated across a rolling lookback window (e.g. 20 minutes prior to failure onset).

Alarming Strategies Evaluated:
  1. CPU Alarm only (cpu_failure_prob >= 0.6)
  2. Memory Alarm only (memory_leak_prob >= 0.6)
  3. Joint (AND) Alarm: Both CPU and Memory alarms fire simultaneously (highest precision)
  4. Joint (OR) Alarm: Either CPU or Memory alarm fires (highest recall)
"""

import pandas as pd
import numpy as np
import os
import logging
from datetime import timedelta

logger = logging.getLogger(__name__)


def compute_mtta_for_alarm_type(
    df: pd.DataFrame,
    alarm_col: str,
    window_minutes: int = 20
) -> pd.DataFrame:
    """
    Computes the Mean Time To Anticipate (MTTA) for each failure event across all project series.

    Function Purpose:
      - Identifies the precise onset timestamp of every failure incident (transition from 0 -> 1).
      - For each failure start (T_fail), searches backward within a `window_minutes` lookback period
        ([T_fail - window_minutes, T_fail)) to locate the earliest raised alarm (T_alarm).
      - Computes:
          MTTA = T_fail - T_alarm (lead time in seconds and minutes).
      - If an alarm was raised before failure onset, marks the incident as anticipated=1.
      - If failure occurred without prior warning in the window, marks anticipated=0 with MTTA=0.

    Parameters:
      df (pd.DataFrame): Telemetry and prediction dataset containing timestamps, project IDs,
                         failure labels, and the specified alarm column.
      alarm_col (str): The column name containing the binary alarm indicator (1 for active alarm, 0 otherwise).
      window_minutes (int): Lookback horizon in minutes before failure onset to search for alarms (default: 20).

    Returns:
      pd.DataFrame: Incident-level DataFrame containing:
        - project_id: Project identifier.
        - service_name: Microservice identifier.
        - t_fail: Timestamp of failure inception.
        - t_alarm: Timestamp of earliest preceding alarm in window.
        - mtta_seconds: Advance warning duration in seconds.
        - mtta_minutes: Advance warning duration in minutes.
        - anticipated: Binary flag (1 if warned in advance, 0 if missed).
    """
    results = []

    # 1. Sort dataset by project and timestamp to guarantee strictly sequential temporal rolling
    df = df.sort_values(by=["project_id", "timestamp"]).reset_index(drop=True)

    # 2. Iterate through each independent project group
    for project_id, proj_df in df.groupby("project_id"):
        proj_df = proj_df.copy().reset_index(drop=True)

        # 3. Detect ground truth failure transition: current row is 1 while previous row was 0
        proj_df["fail_start"] = (proj_df["ground_truth_failure"] == 1) & (proj_df["ground_truth_failure"].shift(1, fill_value=0) == 0)

        fail_times = proj_df[proj_df["fail_start"] == True]["timestamp"].tolist()

        # 4. For each detected failure incident, inspect the lookback window
        for t_fail in fail_times:
            # Lookback window bounds: [T_fail - 20 min, T_fail)
            start_window = t_fail - timedelta(minutes=window_minutes)

            # Filter data points that fell within this specific lookback window
            lookback_df = proj_df[(proj_df["timestamp"] >= start_window) & (proj_df["timestamp"] < t_fail)]

            # Locate all alarm activations within this lookback window
            alarms_in_window = lookback_df[lookback_df[alarm_col] == 1]

            if not alarms_in_window.empty:
                # 5a. Successfully Anticipated: Find the earliest warning alarm
                t_alarm = alarms_in_window["timestamp"].min()
                mtta_seconds = (t_fail - t_alarm).total_seconds()

                results.append({
                    "project_id": project_id,
                    "service_name": proj_df["service_name"].iloc[0] if "service_name" in proj_df.columns else "srv-generic-backend",
                    "t_fail": t_fail,
                    "t_alarm": t_alarm,
                    "mtta_seconds": mtta_seconds,
                    "mtta_minutes": mtta_seconds / 60.0,
                    "anticipated": 1
                })
            else:
                # 5b. Missed Incident: Failure occurred without any alarm in the lookback window
                results.append({
                    "project_id": project_id,
                    "service_name": proj_df["service_name"].iloc[0] if "service_name" in proj_df.columns else "srv-generic-backend",
                    "t_fail": t_fail,
                    "t_alarm": pd.NaT,
                    "mtta_seconds": 0.0,
                    "mtta_minutes": 0.0,
                    "anticipated": 0
                })

    return pd.DataFrame(results)


def analyze_mtta_strategies(
    predictions_path: str = "outputs/cpu_predictions.csv",
    output_dir: str = "outputs"
) -> pd.DataFrame:
    """
    Evaluates and compares Mean Time To Anticipate (MTTA) across four alarming strategies.

    Function Purpose:
      - Reads model prediction outputs from CSV.
      - Normalizes timestamps and extracts CPU and memory failure probabilities.
      - Defines and benchmarks four alarm strategies:
          1. CPU_Only: Alarms when cpu_failure_prob >= 0.6.
          2. Memory_Only: Alarms when memory_leak_prob >= 0.6.
          3. Joint_AND: Alarms only when BOTH CPU and Memory reach the threshold.
          4. Joint_OR: Alarms when EITHER CPU or Memory reaches the threshold.
      - Computes key statistical benchmarks per strategy:
          * Anticipation Rate (% of incidents anticipated before onset).
          * Mean MTTA (average advance warning minutes).
          * Standard Deviation and Range [min, max] of lead times.
      - Saves combined event-level MTTA results to `outputs/cpu_mtta_results.csv`.

    Parameters:
      predictions_path (str): Filepath to the predictions CSV generated by validation.
      output_dir (str): Directory where the MTTA results CSV will be stored.

    Returns:
      pd.DataFrame: Concatenated event-level MTTA records across all four strategies.

    Raises:
      FileNotFoundError: If the predictions file does not exist.
    """
    if not os.path.exists(predictions_path):
        raise FileNotFoundError(f"Predictions file not found: {predictions_path}")

    # 1. Load predictions CSV
    df = pd.read_csv(predictions_path)

    # 2. Normalize timestamp column
    ts_col = "timestamp_dt" if "timestamp_dt" in df.columns else "timestamp"
    df["timestamp"] = pd.to_datetime(df[ts_col], errors="coerce")

    # 3. Ensure memory probability column exists
    if "memory_prob" in df.columns and "memory_leak_prob" not in df.columns:
        df["memory_leak_prob"] = df["memory_prob"]
    elif "memory_leak_prob" not in df.columns:
        df["memory_leak_prob"] = 0.0

    # 4. Construct binary alarm states for all 4 strategies
    df["cpu_alarm"] = (df["cpu_failure_prob"] >= 0.6).astype(int)
    df["mem_alarm"] = (df["memory_leak_prob"] >= 0.6).astype(int)
    df["joint_and_alarm"] = ((df["cpu_alarm"] == 1) & (df["mem_alarm"] == 1)).astype(int)
    df["joint_or_alarm"] = ((df["cpu_alarm"] == 1) | (df["mem_alarm"] == 1)).astype(int)

    strategies = {
        "CPU_Only": "cpu_alarm",
        "Memory_Only": "mem_alarm",
        "Joint_AND": "joint_and_alarm",
        "Joint_OR": "joint_or_alarm"
    }

    all_mtta_results = []

    logger.info("=== Computing MTTA for different Alarm Strategies ===")
    # 5. Evaluate MTTA for each strategy
    for strategy_name, alarm_col in strategies.items():
        mtta_df = compute_mtta_for_alarm_type(df, alarm_col)
        mtta_df["strategy"] = strategy_name
        all_mtta_results.append(mtta_df)

        # Calculate summary statistics for successfully anticipated events
        anticipated_df = mtta_df[mtta_df["anticipated"] == 1]

        if not anticipated_df.empty:
            mean_mtta = anticipated_df["mtta_minutes"].mean()
            std_mtta = anticipated_df["mtta_minutes"].std()
            min_mtta = anticipated_df["mtta_minutes"].min()
            max_mtta = anticipated_df["mtta_minutes"].max()
        else:
            mean_mtta, std_mtta, min_mtta, max_mtta = 0.0, 0.0, 0.0, 0.0

        anticipation_rate = mtta_df["anticipated"].mean() * 100.0

        # Log detailed metrics for reporting and thesis validation
        logger.info(f"Strategy: {strategy_name}")
        logger.info(f"  Anticipation Rate: {anticipation_rate:.1f}%")
        logger.info(f"  Mean MTTA:         {mean_mtta:.2f} mins ({mean_mtta*60:.1f} secs)")
        logger.info(f"  Std Dev MTTA:      {std_mtta:.2f} mins ({std_mtta*60:.1f} secs)")
        logger.info(f"  MTTA Range:        [{min_mtta:.1f}, {max_mtta:.1f}] mins")

    combined_mtta_df = pd.concat(all_mtta_results, ignore_index=True)

    # 6. Persist combined results to CSV
    os.makedirs(output_dir, exist_ok=True)
    mtta_path = os.path.join(output_dir, "cpu_mtta_results.csv")
    combined_mtta_df.to_csv(mtta_path, index=False)
    logger.info(f"Saved combined MTTA results to {mtta_path}")

    return combined_mtta_df


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        analyze_mtta_strategies()
    except Exception as e:
        logger.error(f"MTTA self-test failed: {e}")
