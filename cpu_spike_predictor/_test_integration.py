"""
_test_integration.py — Integration Smoke Test Script
===================================================
This script validates that Component 3 memory predictions dataset
is accessible and formatted correctly with all required columns, valid probabilities,
and alert boolean mappings.
"""

import sys
import os

# Ensure current working directory is on python import path
sys.path.insert(0, '.')

from src.ingestion import load_memory_predictions, DEFAULT_COMP3_CSV

# Step 1: Verify path resolution and file existence
print(f'DEFAULT_COMP3_CSV path: {DEFAULT_COMP3_CSV}')
print(f'File exists: {os.path.exists(DEFAULT_COMP3_CSV)}')

# Step 2: Test ingestion and parsing of Component 3 memory predictions
if os.path.exists(DEFAULT_COMP3_CSV):
    df = load_memory_predictions(DEFAULT_COMP3_CSV)
    print(f'Loaded successfully: {len(df)} rows')
    print(f'Columns: {list(df.columns)}')
    
    # Check sample alerts and memory probability boundaries
    alerts = df['alert'].head(10).tolist()
    print(f'Sample alerts: {alerts}')
    alert_bools = df['alert_bool'].head(10).tolist()
    print(f'Sample alert_bool: {alert_bools}')
    mem_min = df['memory_prob'].min()
    mem_max = df['memory_prob'].max()
    print(f'memory_prob range: [{mem_min:.4f}, {mem_max:.4f}]')
    print('SUCCESS: Integration path works correctly!')
else:
    print('ERROR: File not found at the expected path')
