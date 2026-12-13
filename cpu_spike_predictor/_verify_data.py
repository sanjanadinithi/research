"""
_verify_data.py — Telemetry Dataset Verification Script
=======================================================
This utility script performs health and sanity checks on the raw datasets
from Component 2 (Queue-Aware CPU Spike Analyzer) and Component 3 (Memory Usage Predictor).
It validates that file paths resolve, CSV files can be parsed, and expected rows
and labels are loaded properly into memory.
"""

import sys
import os

# Ensure current working directory is on python import path
sys.path.insert(0, '.')

from src.ingestion import (
    load_cpu_features,
    load_memory_predictions,
    DEFAULT_COMP2_CSV,
    DEFAULT_COMP3_CSV,
)

# Step 1: Check existence of Component 2 CSV dataset path
print('Component 2 path:', DEFAULT_COMP2_CSV)
print('  Exists:', os.path.exists(DEFAULT_COMP2_CSV))
print()

# Step 2: Check existence of Component 3 CSV dataset path
print('Component 3 path:', DEFAULT_COMP3_CSV)
print('  Exists:', os.path.exists(DEFAULT_COMP3_CSV))
print()

# Step 3: Load and verify Component 2 (CPU/Queue) features
cpu_df = load_cpu_features(DEFAULT_COMP2_CSV)
print('Component 2 loaded OK:')
print('  Rows:', len(cpu_df))
print('  Failure rows:', cpu_df['label'].sum() if 'label' in cpu_df.columns else 'N/A')
print('  Projects:', sorted(cpu_df['project_id'].unique()) if 'project_id' in cpu_df.columns else [])
print()

# Step 4: Load and verify Component 3 (Memory) predictions
mem_df = load_memory_predictions(DEFAULT_COMP3_CSV)
print('Component 3 loaded OK:')
print('  Rows:', len(mem_df))
print('  Memory alerts:', mem_df['alert_bool'].sum() if 'alert_bool' in mem_df.columns else 'N/A')
print('  Services:', sorted(mem_df['service_name'].unique()) if 'service_name' in mem_df.columns else [])
print()

print('Both datasets ready.')
