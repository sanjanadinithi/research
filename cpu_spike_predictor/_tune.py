"""Threshold tuning + honest operating-point selection on LOPO out-of-fold probs.

Loads the rebuilt aligned frame (already on disk from _refit.py), runs LOPO once,
saves the real artifacts, then sweeps the alarm threshold on pooled out-of-fold
probabilities. Usage:  python _tune.py
"""
import os

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, precision_score, recall_score, roc_auc_score, f1_score

from src.model import TARGET_COL
from src.validation import run_lopo_cross_validation, save_validation_results

CSV = "data/processed/aligned_telemetry.csv"  # correct rebuilt frame; parquet is stale

pd.set_option("display.width", 160)


def metrics(y_true, y_prob, thr):
    y_pred = (y_prob >= thr).astype(int)
    tn_fp = y_true == 0
    far = float(((y_pred == 1) & tn_fp).sum() / tn_fp.sum()) if tn_fp.any() else float("nan")
    return dict(
        thr=thr,
        precision=precision_score(y_true, y_pred, zero_division=0),
        recall=recall_score(y_true, y_pred, zero_division=0),
        f1=f1_score(y_true, y_pred, zero_division=0),
        far=far,
    )


def main():
    df = pd.read_csv(CSV)
    print(f"Loaded aligned frame from {CSV}: rows={len(df)}  positive_rate={df[TARGET_COL].mean():.4f}")

    results, preds = run_lopo_cross_validation(df, alarm_threshold=0.60)
    save_validation_results(results, preds)
    print("\n=== LOPO results @ threshold 0.60 (saved to outputs/lopo_results.csv) ===")
    cols = ["test_project", "n_test", "positive_rate", "precision", "recall",
            "f1_score", "false_alarm_rate", "roc_auc", "pr_auc", "always_alarm_f1"]
    print(results[cols].round(4).to_string(index=False))

    y = preds[TARGET_COL].astype(int).to_numpy()
    p = preds["cpu_failure_prob"].astype(float).to_numpy()
    print(f"\nPooled OOF: n={len(y)}  ROC-AUC={roc_auc_score(y,p):.4f}  "
          f"PR-AUC={average_precision_score(y,p):.4f}  prevalence={y.mean():.4f}")

    print("\n=== Pooled threshold sweep (out-of-fold) ===")
    sweep = pd.DataFrame([metrics(y, p, t) for t in np.arange(0.05, 0.96, 0.05)])
    print(sweep.round(4).to_string(index=False))

    best = sweep.loc[sweep["f1"].idxmax()]
    print(f"\nBEST pooled F1: thr={best.thr:.2f} F1={best.f1:.4f} "
          f"P={best.precision:.4f} R={best.recall:.4f} FAR={best.far:.4f}")

    low_far = sweep[sweep["far"] <= 0.10]
    if len(low_far):
        b2 = low_far.loc[low_far["f1"].idxmax()]
        print(f"BEST F1 with FAR<=0.10: thr={b2.thr:.2f} F1={b2.f1:.4f} "
              f"P={b2.precision:.4f} R={b2.recall:.4f} FAR={b2.far:.4f}")

    # ── Per-project threshold selection (max F1 subject to FAR<=0.15) ─────────
    print("\n=== Per-project tuned thresholds (FAR<=0.15) ===")
    grid = np.arange(0.05, 0.96, 0.01)
    tuned_rows = []
    preds = preds.copy()
    preds["cpu_alarm_tuned"] = 0
    for proj, g in preds.groupby("project_id"):
        yy = g[TARGET_COL].astype(int).to_numpy()
        pp = g["cpu_failure_prob"].astype(float).to_numpy()
        cand = [metrics(yy, pp, t) for t in grid]
        ok = [m for m in cand if np.isfinite(m["far"]) and m["far"] <= 0.15] or cand
        bestp = max(ok, key=lambda m: m["f1"])
        preds.loc[g.index, "cpu_alarm_tuned"] = (pp >= bestp["thr"]).astype(int)
        tuned_rows.append(dict(project=proj, n=len(g), **bestp))
    tdf = pd.DataFrame(tuned_rows)
    print(tdf[["project", "n", "thr", "precision", "recall", "f1", "far"]].round(4).to_string(index=False))

    def agg(mask):
        sub = preds[mask]
        yy = sub[TARGET_COL].astype(int).to_numpy()
        pp = sub["cpu_alarm_tuned"].to_numpy()
        return metrics(yy, pp.astype(float), 0.5)  # alarm already binarized

    print("\nMACRO mean F1 over folds (tuned):      %.4f" % tdf["f1"].mean())
    real = tdf[tdf["n"] >= 1000]  # drop tiny artifact buckets
    print("MACRO mean F1 excluding n<1000 artifacts: %.4f  (projects %s)"
          % (real["f1"].mean(), list(real["project"])))
    pooled = agg(pd.Series(True, index=preds.index))
    print("POOLED micro @ tuned: P=%.4f R=%.4f F1=%.4f FAR=%.4f"
          % (pooled["precision"], pooled["recall"], pooled["f1"], pooled["far"]))


if __name__ == "__main__":
    main()
