"""Lean re-fit: rebuild the frame from the CURRENT Comp2 schema (via the fixed
ingestion), report the new label distribution, and run LOPO only (no SHAP/plot).

Usage:  python _refit.py
"""
import time

import pandas as pd

from src.ingestion import (
    load_cpu_features,
    load_memory_predictions,
    merge_datasets,
    save_aligned_telemetry,
)
from src.model import TARGET_COL
from src.validation import run_lopo_cross_validation

pd.set_option("display.width", 160)


def main():
    t0 = time.time()
    cpu = load_cpu_features()
    print(f"Comp2 loaded in {time.time()-t0:.1f}s: rows={len(cpu)}")

    mem = load_memory_predictions()
    merged = merge_datasets(cpu, mem)
    save_aligned_telemetry(merged)
    print(f"Aligned frame rebuilt: rows={len(merged)}  cols={len(merged.columns)}")

    pos = int(merged[TARGET_COL].sum())
    print(f"project_id distribution:\n{merged['project_id'].value_counts()}")
    print(f"imminent_failure positive rate: {pos/len(merged):.4f}  ({pos}/{len(merged)})")
    print(f"ground_truth_failure rate:      {merged['ground_truth_failure'].mean():.4f}")

    print("\n=== LOPO (default alarm_threshold=0.60) ===")
    lopo = run_lopo_cross_validation(merged)
    print(lopo.to_string(index=False))
    agg = lopo["imminent_failure__actual"].sum()
    pred = lopo["imminent_failure__predicted"].sum()
    print(f"actual positives={agg:.0f} predicted={pred:.0f} across {len(lopo)} folds")


if __name__ == "__main__":
    main()
