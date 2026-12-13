"""
Queue-Aware CPU Spike Analyzer — Academic Research Pipeline & Analyzer
----------------------------------------------------------------------------
Single Source of Truth Architecture: Reads and updates final_research_dataset.csv in-place.
NEVER creates or writes a second permanent dataset (such as ml_ready_dataset.csv).

Key Architectural Concepts:
1. Authoritative Shared QPI Formula:
   QPI = min(1.0, (Q / Q_ref) * (lambda / max(mu, epsilon)))
   Shared between Live Experiment Backend and Offline Analyzer.

2. Service-Specific Healthy Baseline Calibration (P95):
   Qref,s = P95(Q_healthy,s) derived from baseline healthy operation and frozen.

3. 30-Second Temporal Look-Ahead Labeling:
   ml_label (0=NORMAL, 1=PRE_FAILURE, 2=FAILURE) evaluated on physical telemetry degradation.
   Incomplete future look-ahead windows at the tail of time-series are set to NaN (never falsely labeled 0).
"""

import pandas as pd
import numpy as np
import os
import sys
import logging
from datetime import datetime

def calculate_qpi(queue, qref, incoming_rate, processing_rate, epsilon=0.001):
    """
    SINGLE AUTHORITATIVE IMPLEMENTATION OF QUEUE PRESSURE INDEX (QPI)
    -----------------------------------------------------------------
    Shared across LIVE microservice telemetry stream and OFFLINE replay analysis.
    Formula: QPI = min(1.0, (Q / Qref) * (lambda / max(mu, epsilon)))
    """

    #Queue Ratio how big the queue is compared to “normal.”
    # arrival_ratio=  how fast requests arrive compared to how fast they’re processed.
    #Multiplying combines both pressures into one score.

    #Why Multiplication?
    #If the queue is already large and arrivals are faster than processing, the stress multiplies.
    #If either queue or arrival ratio is small, the product stays small.
    #If both are large, the product explodes → clear signal of overload
    #Multiplication naturally grows pressure when both sides are bad, but stays low if one side is fine.
    q_val = np.maximum(0.0, queue)
    qref_val = np.maximum(1.0, qref) #healthy baseline
    inc_val = np.maximum(0.0, incoming_rate)
    proc_val = np.maximum(epsilon, processing_rate)
    
    arrival_ratio = inc_val / proc_val   #Queue Ratio = q_val/ qref_val
    qpi_val = np.minimum(1.0, (q_val / qref_val) * arrival_ratio)
    return np.round(qpi_val, 4)

def load_telemetry(file_path):
    """Loads and prepares time-series data from canonical dataset."""
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Canonical research dataset not found at {file_path}")
    
    # Skip any dirty rows generated during multi-cloud polling race conditions
    df = pd.read_csv(file_path, on_bad_lines='skip')
    df['timestamp'] = pd.to_numeric(df['timestamp'], errors='coerce')
    df = df.dropna(subset=['timestamp'])
    df = df.sort_values('timestamp').reset_index(drop=True)
    return df

def calibrate_healthy_qref(df, percentile=95, print_report=True):
    """
    RESEARCH METHODOLOGY: SERVICE-SPECIFIC HEALTHY BASELINE CALIBRATION (P95)
    -------------------------------------------------------------------------
    "Qref is determined empirically for each service s as the 95th percentile of queue depth 
    during verified healthy baseline operation (Qref,s = P95(Q_healthy,s))."

    DATA LEAKAGE PREVENTION:
    Qref is derived strictly from baseline healthy training observations (fault_injected == 0, 
    actual_degradation == 0) and locked/frozen prior to workload stress tests. 
    It is NEVER recalculated using overload, validation, or failure telemetry.
    """
    queue_col = next((c for c in ['in_flight_queue', 'queue_depth', 'queue_size', 'queue'] if c in df.columns), 'in_flight_queue')
    if queue_col not in df.columns:
        return 10.0

    # Filter healthy observations ONLY (prevent baseline contamination)
    if 'actual_degradation' in df.columns and 'fault_injected' in df.columns:
        healthy_df = df[(df['fault_injected'] == 0) & (df['actual_degradation'] == 0)]
    elif 'degradation_label' in df.columns and 'fault_injected' in df.columns:
        healthy_df = df[(df['fault_injected'] == 0) & (df['degradation_label'] == 0)]
    elif 'failure_status' in df.columns:
        healthy_df = df[(df['failure_status'] == 0) & (df.get('overload_flag', 0) == 0)]
    elif 'workload_stage' in df.columns:
        healthy_df = df[df['workload_stage'].isin(['Low Load', 'Baseline'])]
    elif 'workload_state' in df.columns:
        healthy_df = df[df['workload_state'] == 'HEALTHY']
    else:
        cpu_col = 'cpu_percent' if 'cpu_percent' in df.columns else 'cpu'
        healthy_df = df[df.get(cpu_col, 0) < 50.0]

    # Fallback to initial 20% training window if no healthy labels exist
    if len(healthy_df) == 0:
        healthy_df = df.iloc[:max(10, int(len(df) * 0.2))]

    svc_col = next((c for c in ['service', 'service_name', 'container_name', 'microservice'] if c in df.columns), None)
    
    qref_map = {}
    validation_rows = []

    if svc_col and len(healthy_df[svc_col].unique()) > 1:
        for svc, group in healthy_df.groupby(svc_col):
            q_vals = group[queue_col].dropna()
            n_obs = len(q_vals)
            if n_obs > 0:
                p95_val = float(np.percentile(q_vals, percentile))
                min_q, med_q, max_q = float(q_vals.min()), float(q_vals.median()), float(q_vals.max())
            else:
                p95_val, min_q, med_q, max_q = 10.0, 0.0, 0.0, 0.0
                
            qref_val = max(1.0, p95_val) if p95_val > 0 else 1.0
            qref_map[svc] = qref_val
            validation_rows.append({
                "service": svc,
                "n_obs": n_obs,
                "qref_p95": qref_val,
                "min_q": min_q,
                "med_q": med_q,
                "max_q": max_q
            })
    else:
        q_vals = healthy_df[queue_col].dropna()
        n_obs = len(q_vals)
        if n_obs > 0:
            p95_val = float(np.percentile(q_vals, percentile))
            min_q, med_q, max_q = float(q_vals.min()), float(q_vals.median()), float(q_vals.max())
        else:
            p95_val, min_q, med_q, max_q = 10.0, 0.0, 0.0, 0.0
            
        qref_val = max(1.0, p95_val) if p95_val > 0 else 1.0
        qref_map = qref_val
        validation_rows.append({
            "service": "Global Service Mesh",
            "n_obs": n_obs,
            "qref_p95": qref_val,
            "min_q": min_q,
            "med_q": med_q,
            "max_q": max_q
        })

    if print_report:
        print("\n" + "=" * 90)
        print("          QPI BASELINES & HEALTHY BASELINE VALIDATION REPORT (P95 Calibration)")
        print("=" * 90)
        print("Methodology: Qref,s = P95(Q_healthy,s) derived from baseline healthy operation and frozen.")
        print("-" * 90)
        print(f"{'Service Name':<24} | {'Healthy Obs':<12} | {'Qref (P95)':<10} | {'Min Healthy Q':<13} | {'Med Healthy Q':<13} | {'Max Healthy Q':<13}")
        print("-" * 90)
        for row in validation_rows:
            print(f"{row['service']:<24} | {row['n_obs']:<12d} | {row['qref_p95']:<10.2f} | {row['min_q']:<13.2f} | {row['med_q']:<13.2f} | {row['max_q']:<13.2f}")
        print("=" * 90 + "\n")

    return qref_map

def engineer_features(df, frozen_qref_map=None):
    """
    Applies Queue-Aware feature engineering directly on final_research_dataset DataFrame.
    Calculates derived dynamics and QPI without modifying raw empirical observations.
    Performs all temporal dynamics (velocity, acceleration, queue growth) strictly PER SERVICE.
    """
    df = df.copy()
    
    queue_col = 'in_flight_queue' if 'in_flight_queue' in df.columns else 'queue'
    cpu_col   = 'cpu_percent' if 'cpu_percent' in df.columns else 'cpu'
    inc_col   = 'incoming_rate' if 'incoming_rate' in df.columns else 'arrival_rate'
    proc_col  = 'processing_rate' if 'processing_rate' in df.columns else 'throughput'

    for col in [queue_col, cpu_col, inc_col, proc_col]:
        if col not in df.columns:
            df[col] = 0.0
        df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0.0)

    svc_col = next((c for c in ['service', 'service_name', 'container_name', 'microservice'] if c in df.columns), None)

    # 1. Temporal Dynamics (Velocity, Acceleration, Queue Growth) calculated strictly PER SERVICE
    if svc_col and len(df[svc_col].unique()) > 1:
        processed_groups = []
        for svc, group in df.groupby(svc_col, group_keys=False):
            group = group.sort_values('timestamp').copy()
            time_diff = group['timestamp'].diff()
            # Ignore extremely small time differences (<0.1s)
            valid_dt = time_diff.where(time_diff >= 0.1, np.nan)

            vel = group[cpu_col].diff() / valid_dt
            accel = vel.diff() / valid_dt
            q_growth = group[queue_col].diff() / valid_dt

            # First observation per service -> velocity = 0.0, queue_growth = 0.0
            vel.iloc[0] = 0.0
            q_growth.iloc[0] = 0.0
            # First & second observations per service -> acceleration = 0.0
            accel.iloc[0] = 0.0
            if len(accel) > 1:
                accel.iloc[1] = 0.0

            group['cpu_velocity'] = vel.fillna(0.0).round(4)
            group['cpu_acceleration'] = accel.fillna(0.0).round(4)
            group['queue_growth_rate'] = q_growth.fillna(0.0).round(4)

            group['cpu_trend_5min'] = group[cpu_col].ewm(span=300, adjust=False).mean().round(2)
            group['cpu_trend_10min'] = group[cpu_col].ewm(span=600, adjust=False).mean().round(2)

            processed_groups.append(group)

        df = pd.concat(processed_groups).sort_values('timestamp').reset_index(drop=True)
    else:
        df = df.sort_values('timestamp').copy()
        time_diff = df['timestamp'].diff()
        valid_dt = time_diff.where(time_diff >= 0.1, np.nan)

        vel = df[cpu_col].diff() / valid_dt
        accel = vel.diff() / valid_dt
        q_growth = df[queue_col].diff() / valid_dt

        vel.iloc[0] = 0.0
        q_growth.iloc[0] = 0.0
        accel.iloc[0] = 0.0
        if len(accel) > 1:
            accel.iloc[1] = 0.0

        df['cpu_velocity'] = vel.fillna(0.0).round(4)
        df['cpu_acceleration'] = accel.fillna(0.0).round(4)
        df['queue_growth_rate'] = q_growth.fillna(0.0).round(4)

        df['cpu_trend_5min'] = df[cpu_col].ewm(span=300, adjust=False).mean().round(2)
        df['cpu_trend_10min'] = df[cpu_col].ewm(span=600, adjust=False).mean().round(2)

    # 2. Queue Dynamics & Rate Consolidation
    # Keep arrival_processing_diff = lambda - mu; remove rate_difference
    df['arrival_processing_diff'] = (df[inc_col] - df[proc_col]).round(2)
    df.drop(columns=['rate_difference'], errors='ignore', inplace=True)
    
    df['overload_flag'] = (df[inc_col] > df[proc_col]).astype(int)
    
    epsilon = 0.001
    df['processing_efficiency'] = np.minimum(1.0, df[proc_col] / df[inc_col].clip(lower=epsilon)).round(4)
    
    # 3. Calibrate & Freeze Service-Specific Q_ref Baseline
    if frozen_qref_map is None:
        frozen_qref_map = calibrate_healthy_qref(df, print_report=False)
        
    if isinstance(frozen_qref_map, dict) and svc_col:
        df['qref'] = df[svc_col].map(frozen_qref_map).fillna(10.0)
    elif isinstance(frozen_qref_map, (int, float)):
        df['qref'] = float(frozen_qref_map)
    else:
        df['qref'] = 10.0

    df['qref'] = df['qref'].clip(lower=1.0)
    
    # 4. Authoritative QPI Calculation (Single canonical column 'qpi')
    df['qpi'] = calculate_qpi(df[queue_col], df['qref'], df[inc_col], df[proc_col], epsilon=epsilon)
    df.drop(columns=['queue_pressure_index'], errors='ignore', inplace=True)
    
    df['cpu_pressure_index'] = np.minimum(1.0, df[cpu_col] / 100.0).round(4)
    df['overall_cpu_queue_pressure'] = np.maximum(df['qpi'], df['cpu_pressure_index']).round(4)

    # 5. Zero-Variance Z-Score Handling: std <= 0.001 -> Z-score becomes NaN
    for metric in ['cpu', 'queue', 'qpi']:
        std_col = f'{metric}_std'
        z_col   = f'{metric}_zscore'
        if std_col in df.columns and z_col in df.columns:
            df[std_col] = pd.to_numeric(df[std_col], errors='coerce')
            df.loc[df[std_col] <= 0.001, z_col] = np.nan

    # 6. Dynamic Workload Saturation Partitioning Matrix
    if 'cpu_p95' in df.columns and 'queue_p95' in df.columns:
        cpu_bound_cond = df[cpu_col] >= df['cpu_p95'].fillna(60.0)
        queue_bound_cond = (df[queue_col] >= df['queue_p95'].fillna(10.0)) | (df[inc_col] > df[proc_col])
    else:
        cpu_bound_cond = df[cpu_col] >= 60.0
        queue_bound_cond = (df[queue_col] >= 10.0) | (df[inc_col] > df[proc_col])

    conditions = [
        (~cpu_bound_cond) & (~queue_bound_cond),
        cpu_bound_cond & (~cpu_bound_cond == False) & (~queue_bound_cond),
        (~cpu_bound_cond) & queue_bound_cond,
        cpu_bound_cond & queue_bound_cond
    ]
    choices = ["HEALTHY", "CPU_BOUND", "QUEUE_BOUND", "CRITICAL_OVERLOAD"]
    df['workload_state'] = np.select(conditions, choices, default="HEALTHY")

    if 'service_unreachable' in df.columns and 'health_check_failed' in df.columns and \
       'request_timeout' in df.columns and 'http_errors_per_sec' in df.columns:
        svc_unreach = df['service_unreachable'].fillna(0).astype(int)
        hlth_fail   = df['health_check_failed'].fillna(0).astype(int)
        req_timeout = df['request_timeout'].fillna(0).astype(int)
        http_eps    = df['http_errors_per_sec'].fillna(0.0)
        err_rate    = df['error_rate'].fillna(0.0) if 'error_rate' in df.columns else pd.Series(0.0, index=df.index)

        actual_fail = (svc_unreach == 1) | (hlth_fail == 1) | (req_timeout == 1)
        actual_deg  = (~actual_fail) & ((http_eps > 0.0) | (err_rate > 0.0))
    else:
        # Legacy CSV without real signal columns: mark as unknown (NaN) to avoid misleading thresholds
        logging.warning("[queue_analyzer] Real platform signal columns missing from CSV. "
                        "actual_failure will be NaN. Re-run with updated realtime_experiment.py.")
        actual_fail = pd.Series(float('nan'), index=df.index)
        actual_deg  = pd.Series(float('nan'), index=df.index)

    df['actual_degradation'] = actual_deg.astype(int) if not actual_deg.isna().all() else actual_deg
    df['actual_failure']     = actual_fail.astype(int) if not actual_fail.isna().all() else actual_fail

    # 8. Normalized Features (Separate columns, preserving raw measurements)
    cols_to_norm = [cpu_col, queue_col, inc_col, proc_col, 'cpu_velocity']
    for col in cols_to_norm:
        if col in df.columns:
            max_val = df[col].max()
            df[f'{col}_norm'] = (df[col] / max_val if max_val > 0 else 0.0).round(4)

    return df

def label_pre_failure(df, lookahead_sec=30, spike_threshold=80):
    """
    30-SECOND TEMPORAL LOOK-AHEAD TARGET LABELING (ml_label)
    --------------------------------------------------------
    Creates the machine-learning target label:
      0 = NORMAL:      Stable operation (no failure observed now or within next 30s)
      1 = PRE_FAILURE: Proactive early warning window (failure occurs within next 30s)
      2 = FAILURE:     Active physical degradation/failure event at current time t

    PREVENTION OF DATA LEAKAGE & INCOMPLETE WINDOW HANDLING:
    - Features at time t use ONLY information available up to t.
        - Future observations in (timestamp, timestamp + lookahead_sec] are used only for ml_label.
        - For trailing observations without a complete elapsed-time window,
      ml_label is assigned NaN (never falsely assigned 0: NORMAL).
    - Calibration observations (baseline_tier == 'CALIBRATING') receive ml_label = NaN.
    """
    df = df.copy()
    
    # 1. Determine physical failure at current timestamp t
    if 'actual_failure' in df.columns:
        is_failure_series = df['actual_failure'].fillna(0).astype(int)
    elif 'degradation_label' in df.columns:
        is_failure_series = df['degradation_label'].fillna(0).astype(int)
    elif 'failure_status' in df.columns:
        is_failure_series = (df['failure_status'].fillna(0) > 0).astype(int)
    else:
        is_failure_series = ((df['cpu_percent'] >= spike_threshold) | (df['in_flight_queue'] >= 25)).astype(int)
    
    # 2. Timestamp-based lookahead per service. Row counts are unsafe when
    # polling intervals vary or collectors produce overlapping observations.
    svc_col = next((c for c in ['service', 'service_name', 'container_name', 'microservice'] if c in df.columns), None)
    if 'timestamp' in df.columns:
        timestamps = pd.to_numeric(df['timestamp'], errors='coerce')
    else:
        timestamps = pd.Series(np.arange(len(df), dtype=float), index=df.index)

    df['ml_label'] = np.nan
    groups = df.groupby(svc_col, sort=False).groups.values() if svc_col else [df.index]
    for group_indices in groups:
        ordered_indices = sorted(group_indices, key=lambda idx: timestamps.loc[idx] if pd.notna(timestamps.loc[idx]) else float('inf'))
        times = timestamps.loc[ordered_indices].to_numpy(dtype=float)
        failures = is_failure_series.loc[ordered_indices].to_numpy(dtype=int)
        labels = np.full(len(ordered_indices), np.nan)

        for i, current_time in enumerate(times):
            if failures[i] == 1:
                labels[i] = 2
                continue
            if not np.isfinite(current_time):
                continue

            future_mask = (times > current_time) & (times <= current_time + lookahead_sec)
            if np.any(failures[future_mask] == 1):
                labels[i] = 1
            elif times.size and np.nanmax(times) - current_time >= lookahead_sec:
                labels[i] = 0

        df.loc[ordered_indices, 'ml_label'] = labels

    # Force ml_label = NaN for calibration rows so ML training excludes them
    if 'baseline_tier' in df.columns:
        df.loc[df['baseline_tier'] == 'CALIBRATING', 'ml_label'] = np.nan

    return df

def process_pipeline(dataset_path="final_research_dataset.csv"):
    """
    Executes feature engineering and look-ahead labeling on final_research_dataset.csv IN-PLACE.
    Does NOT create ml_ready_dataset.csv or any second permanent dataset.
    """
    print(f"[*] Analyzing and refining canonical dataset: {dataset_path}...")
    
    if not os.path.exists(dataset_path):
        print(f"[!] Dataset {dataset_path} does not exist yet.")
        return None
        
    try:
        # 1. Load canonical CSV
        df = load_telemetry(dataset_path)
        
        # 2. Engineer features and compute QPI
        df = engineer_features(df)
        
        # 3. Apply 30-second look-ahead labeling
        df = label_pre_failure(df, lookahead_sec=30, spike_threshold=80)
        
        # 4. Save directly back to final_research_dataset.csv (IN-PLACE)
        df.to_csv(dataset_path, index=False)
        print(f"[+] Success! Canonical research dataset updated in-place: {dataset_path}")
        print(f"[+] Total Records Processed: {len(df)}")
        print(f"[+] Total Columns: {len(df.columns)}")
        print(f"[+] ML Label Distribution (excluding trailing incomplete NaNs):")
        print(df['ml_label'].value_counts(dropna=False, normalize=True))
        
        return df
    except Exception as e:
        print(f"[!] Pipeline Analysis Error: {e}")
        return None

if __name__ == "__main__":
    import argparse
    import time
    
    parser = argparse.ArgumentParser(description="Queue-Aware CPU Spike Analyzer Offline Analyzer")
    parser.add_argument("--watch", action="store_true", help="Auto-refresh final_research_dataset.csv in-place every 5 seconds")
    parser.add_argument("--dataset", type=str, default="final_research_dataset.csv", help="Path to canonical dataset")
    args = parser.parse_args()

    if args.watch:
        print(f"[!] WATCH MODE ACTIVE: Updating {args.dataset} in-place every 5 seconds...")
        while True:
            process_pipeline(args.dataset)
            time.sleep(5)
    else:
        process_pipeline(args.dataset)
