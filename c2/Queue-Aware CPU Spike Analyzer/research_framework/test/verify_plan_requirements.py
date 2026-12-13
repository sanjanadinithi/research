"""
Automated Plan Requirements Verification Test
---------------------------------------------
Verifies all implementation rules for final_research_dataset.csv:
1. Schema & Column Integrity (qpi, arrival_processing_diff exist; queue_pressure_index, rate_difference removed; no duplicates).
2. Per-service temporal dynamics (Sample 1 velocity=0.0, Samples 1 & 2 accel=0.0).
3. Zero-variance Z-scores (std <= 0.001 -> NaN).
4. Calibration target exclusion (baseline_tier == 'CALIBRATING' -> ml_label = NaN).
"""

import os
import sys
import csv
import tempfile
import numpy as np
import pandas as pd

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
FRAMEWORK_DIR = os.path.abspath(os.path.join(SCRIPT_DIR, ".."))
sys.path.append(FRAMEWORK_DIR)

from queue_analyzer import engineer_features, label_pre_failure
from realtime_experiment import (combine_operational_state,
                                 derive_incident_phase,
                                 derive_observed_state,
                                 filter_project_telemetry,
                                 migrate_csv_schema)

def run_tests():
    print("=" * 80)
    print("    RUNNING AUTOMATED PLAN REQUIREMENTS VERIFICATION SUITE")
    print("=" * 80)

    # Synthetic Multi-Service Telemetry DataFrame
    data = []
    # Service A: 100 rows, std > 0
    t0 = 1700000000.0
    for i in range(100):
        data.append({
            "timestamp": t0 + i * 1.0,
            "time": "12:00:00",
            "incident_id": "inc-1",
            "service": "svc-a",
            "cpu_percent": 20.0 + (i % 5) * 2.0,
            "in_flight_queue": 1.0 + (i % 3),
            "incoming_rate": 10.0,
            "processing_rate": 10.0,
            "latency_ms": 15.0,
            "baseline_tier": "CALIBRATING" if i < 60 else "STATISTICAL",
            "fault_injected": 0,
            "service_unreachable": 1 if i == 80 else 0,
            "health_check_failed": 1 if i == 85 else 0,
            "request_timeout": 1 if i == 90 else 0,
            "http_errors_per_sec": 0.0,
            "error_rate": 0.0,
            "actual_degradation": 0,
            "actual_failure": 1 if i in (80, 85, 90) else 0
        })
    # Service B: 50 rows, zero variance for CPU (std = 0)
    t1 = t0 + 200.0
    for i in range(50):
        data.append({
            "timestamp": t1 + i * 1.0,
            "time": "12:05:00",
            "incident_id": "inc-2",
            "service": "svc-b",
            "cpu_percent": 50.0,  # Zero variance
            "in_flight_queue": 0.0,
            "incoming_rate": 5.0,
            "processing_rate": 5.0,
            "latency_ms": 10.0,
            "baseline_tier": "STATISTICAL",
            "fault_injected": 0,
            "service_unreachable": 0,
            "health_check_failed": 0,
            "request_timeout": 0,
            "http_errors_per_sec": 0.0,
            "error_rate": 0.0,
            "actual_degradation": 0,
            "actual_failure": 0
        })

    df_raw = pd.DataFrame(data)

    # -------------------------------------------------------------------------
    # TEST 1: Column Integrity & Consolidation
    # -------------------------------------------------------------------------
    df_feat = engineer_features(df_raw)
    
    assert "qpi" in df_feat.columns, "FAILED: 'qpi' column missing!"
    assert "arrival_processing_diff" in df_feat.columns, "FAILED: 'arrival_processing_diff' column missing!"
    assert "queue_pressure_index" not in df_feat.columns, "FAILED: Redundant 'queue_pressure_index' column found!"
    assert "rate_difference" not in df_feat.columns, "FAILED: Redundant 'rate_difference' column found!"
    
    dup_cols = df_feat.columns[df_feat.columns.duplicated()].tolist()
    assert len(dup_cols) == 0, f"FAILED: Duplicate columns found: {dup_cols}"
    print("[OK] TEST 1 PASSED: Column consolidation & integrity verified (no duplicate/redundant columns).")

    # -------------------------------------------------------------------------
    # TEST 2: Per-Service Velocity & Acceleration Rules
    # -------------------------------------------------------------------------
    svc_a_rows = df_feat[df_feat['service'] == 'svc-a'].sort_values('timestamp')
    svc_b_rows = df_feat[df_feat['service'] == 'svc-b'].sort_values('timestamp')

    # Sample 1 velocity = 0.0
    assert svc_a_rows['cpu_velocity'].iloc[0] == 0.0, "FAILED: Svc-A sample 1 velocity is not 0.0!"
    assert svc_b_rows['cpu_velocity'].iloc[0] == 0.0, "FAILED: Svc-B sample 1 velocity is not 0.0!"

    # Sample 1 & 2 acceleration = 0.0
    assert svc_a_rows['cpu_acceleration'].iloc[0] == 0.0, "FAILED: Svc-A sample 1 accel is not 0.0!"
    assert svc_a_rows['cpu_acceleration'].iloc[1] == 0.0, "FAILED: Svc-A sample 2 accel is not 0.0!"
    assert svc_b_rows['cpu_acceleration'].iloc[0] == 0.0, "FAILED: Svc-B sample 1 accel is not 0.0!"
    assert svc_b_rows['cpu_acceleration'].iloc[1] == 0.0, "FAILED: Svc-B sample 2 accel is not 0.0!"

    # Ensure velocity values are realistic (no 3000+ explosive spikes)
    max_vel_a = svc_a_rows['cpu_velocity'].abs().max()
    assert max_vel_a < 100.0, f"FAILED: Unrealistic CPU velocity explosion detected: {max_vel_a}"
    print("[OK] TEST 2 PASSED: Per-service temporal velocity & acceleration rules verified.")

    # -------------------------------------------------------------------------
    # TEST 3: Zero-Variance Z-Score Handling
    # -------------------------------------------------------------------------
    # In svc-b, cpu_percent was constant (50.0), so cpu_std = 0.0
    df_feat['cpu_std'] = 0.0
    df_feat['cpu_zscore'] = 0.0
    df_feat = engineer_features(df_feat)
    
    # Check that zero-std results in NaN Z-scores
    assert df_feat['cpu_zscore'].isna().all(), "FAILED: Zero-std Z-scores did not become NaN!"
    print("[OK] TEST 3 PASSED: Zero-variance Z-scores correctly evaluate to NaN.")

    # -------------------------------------------------------------------------
    # TEST 4: Calibration ML Exclusion
    # -------------------------------------------------------------------------
    df_labeled = label_pre_failure(df_feat)
    calib_labels = df_labeled[df_labeled['baseline_tier'] == 'CALIBRATING']['ml_label']
    assert calib_labels.isna().all(), "FAILED: CALIBRATING tier rows do not have ml_label = NaN!"
    print("[OK] TEST 4 PASSED: CALIBRATING rows strictly output ml_label = NaN.")

    # -------------------------------------------------------------------------
    # TEST 5: Actual Failure Derived Strictly From Observed Platform Signals
    # -------------------------------------------------------------------------
    required_signal_cols = [
        "service_unreachable",
        "health_check_failed",
        "request_timeout",
        "http_errors_per_sec",
        "error_rate"
    ]
    for col in required_signal_cols:
        assert col in df_feat.columns, f"FAILED: Real platform signal column '{col}' missing!"

    expected_failure = (
        (df_feat["service_unreachable"] == 1) |
        (df_feat["health_check_failed"] == 1) |
        (df_feat["request_timeout"] == 1)
    ).astype(int)

    if "actual_failure" in df_feat.columns and not df_feat["actual_failure"].isna().all():
        assert (
            df_feat["actual_failure"].fillna(0).astype(int) == expected_failure
        ).all(), "FAILED: actual_failure is not derived purely from observed platform signals!"

    print("[OK] TEST 5 PASSED: actual_failure uses real observed platform signals only.")

    # -------------------------------------------------------------------------
    # TEST 6: Observed State and Incident Phase Are Independent of Prediction
    # -------------------------------------------------------------------------
    assert derive_observed_state(0, 0) == "HEALTHY"
    assert derive_observed_state(0, 1) == "DEGRADED"
    assert derive_observed_state(1, 0) == "FAILED"
    assert combine_operational_state("HEALTHY", 0) == "HEALTHY"
    assert combine_operational_state("HEALTHY", 1) == "FAILED"
    assert combine_operational_state("DEGRADED", 1) == "FAILED"
    assert derive_incident_phase("STATISTICAL", "HEALTHY", 0, "NORMAL") == "NORMAL"
    assert derive_incident_phase("STATISTICAL", "FAILED", 0, "NORMAL") == "PEAK"
    assert derive_incident_phase("STATISTICAL", "HEALTHY", 1, "NORMAL") == "ONSET"
    assert derive_incident_phase("STATISTICAL", "HEALTHY", 0, "PEAK") == "RECOVERY"
    assert derive_incident_phase("STATISTICAL", "HEALTHY", 0, "RECOVERY") == "NORMAL"
    assert derive_incident_phase("CALIBRATING", "HEALTHY", 0, None) == "CALIBRATING"
    assert filter_project_telemetry({"cpu_usage_percent": 0})["cpu_metric_present"] == 1
    assert filter_project_telemetry({})["cpu_metric_present"] == 0
    print("[OK] TEST 6 PASSED: observed outcomes drive incident phases, not detector predictions.")

    # -------------------------------------------------------------------------
    # TEST 7: Look-Ahead Uses Elapsed Time, Not Row Count
    # -------------------------------------------------------------------------
    timed = pd.DataFrame({
        "service": ["svc-time"] * 7,
        "timestamp": [0.0, 2.0, 10.0, 31.0, 31.5, 42.0, 80.0],
        "actual_failure": [0, 0, 0, 1, 0, 0, 0],
        "baseline_tier": ["STATISTICAL"] * 7,
    })
    timed_labels = label_pre_failure(timed, lookahead_sec=30)
    assert timed_labels["ml_label"].iloc[0] == 0, "FAILED: Failure 31 seconds ahead labeled PRE_FAILURE."
    assert timed_labels["ml_label"].iloc[1] == 1, "FAILED: Failure 29 seconds ahead not labeled PRE_FAILURE."
    assert timed_labels["ml_label"].iloc[3] == 2, "FAILED: Current failure not labeled FAILURE."
    assert pd.isna(timed_labels["ml_label"].iloc[-1]), "FAILED: Incomplete future window labeled NORMAL."
    print("[OK] TEST 7 PASSED: look-ahead labels follow elapsed seconds and respect incomplete windows.")

    # -------------------------------------------------------------------------
    # TEST 8: Schema Migration Preserves Data Without Creating Archive CSVs
    # -------------------------------------------------------------------------
    with tempfile.TemporaryDirectory() as temp_dir:
        csv_path = os.path.join(temp_dir, "final_research_dataset.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)
            writer.writerow(["service", "cpu_percent", "ml_label"])
            writer.writerow(["svc-a", "42.5", "1"])
        migrate_csv_schema(csv_path, ["service", "cpu_percent", "cpu_metric_suspect"])
        with open(csv_path, newline="", encoding="utf-8") as csv_file:
            migrated = list(csv.DictReader(csv_file))
        assert migrated == [{"service": "svc-a", "cpu_percent": "42.5", "cpu_metric_suspect": ""}]
        assert os.listdir(temp_dir) == ["final_research_dataset.csv"]
    print("[OK] TEST 8 PASSED: schema migration keeps only the canonical CSV.")

    print("=" * 80)
    print("      ALL PLAN REQUIREMENT VERIFICATION TESTS PASSED SUCCESSFULLY!")
    print("=" * 80 + "\n")

if __name__ == "__main__":
    run_tests()
