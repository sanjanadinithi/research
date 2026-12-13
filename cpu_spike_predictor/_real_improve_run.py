"""Real-data improvement run — honest experiments on the ACTUAL Component 2/3 data.

Two legitimate attempts to improve the real results (no data fabrication):

  A) Time-to-failure ALARM on the p10 quantile instead of p50.
     The p50 (median) TTF alarm was degenerate on real data because failures are
     sparse/abrupt, so the conditional median sits at the 30-min cap and no
     `p50 <= k` rule ever fires. A lower quantile (p10) is an optimistic bound
     that can dip below the horizon near a failure. We try both quantile families,
     pick the best (quantile, k) on VALIDATION, then test ONCE.

  B) Classifier with Component 3 MEMORY features merged in.
     The production CPU model deliberately excludes memory to avoid leakage. Here
     we honestly measure the effect of adding contemporaneous memory features
     (memory_prob, memory_leak_prob) by comparing CPU-only vs CPU+memory on the
     same chronological split, threshold chosen on VALIDATION, tested ONCE.
     NOTE: memory is merged by (project_id, service_name); if the real Component 3
     keys do not line up, memory defaults to healthy/0 and adds nothing — that is
     reported as-is, not hidden.

All selection is on validation only; the final time block is touched once.
Results are written to a NEW folder outputs/real_improve_run_<UTC>/ and are REAL.

Usage:  python _real_improve_run.py
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier

from src.ingestion import (load_cpu_features, load_memory_predictions, merge_datasets,
                          DEFAULT_COMP2_CSV, DEFAULT_COMP3_CSV, COMP2_CPU_FEATURE_COLUMNS)

TARGET = "imminent_failure"
TRAIN_FRACTION, TEST_FRACTION, PURGE_MIN = 0.65, 0.20, 5.0
GRID = np.arange(0.02, 0.99, 0.01)
MEM_FEATS = ["memory_prob", "memory_leak_prob"]
TTF_TRAIN_CAP = 30000

STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
RUN_DIR = os.path.join("outputs", f"real_improve_run_{STAMP}")
os.makedirs(RUN_DIR, exist_ok=True)


def cm(y_true, y_pred):
    y_true = np.asarray(y_true).astype(int)
    y_pred = np.asarray(y_pred).astype(int)
    tn = int(((y_true == 0) & (y_pred == 0)).sum())
    fp = int(((y_true == 0) & (y_pred == 1)).sum())
    fn = int(((y_true == 1) & (y_pred == 0)).sum())
    tp = int(((y_true == 1) & (y_pred == 1)).sum())
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    far = fp / (tn + fp) if (tn + fp) else 0.0
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "precision": round(prec, 4),
            "recall": round(rec, 4), "f1": round(f1, 4), "false_alarm_rate": round(far, 4)}


def choose_threshold(y_val, prob_val):
    return float(max(GRID, key=lambda t: cm(y_val, prob_val >= t)["f1"]))


def auc(y_true, prob):
    from sklearn.metrics import average_precision_score, roc_auc_score
    y_true = np.asarray(y_true).astype(int)
    rauc = float(roc_auc_score(y_true, prob)) if np.unique(y_true).size == 2 else float("nan")
    pauc = float(average_precision_score(y_true, prob))
    return {"roc_auc": round(rauc, 4), "pr_auc": round(pauc, 4)}


def add_split_masks(df):
    df = df.sort_values(["service_name", "timestamp"]).reset_index(drop=True)
    ts = pd.to_numeric(df["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    df["_train"] = ts < (q_train - purge)
    df["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    df["_test"] = ts >= q_test
    df["_final_train"] = ts < (q_test - purge)
    return df, {"rows_train": int(df["_train"].sum()), "rows_val": int(df["_val"].sum()),
                 "rows_final_train": int(df["_final_train"].sum()), "rows_test": int(df["_test"].sum())}


def matrix(df, cols):
    X = df[cols].copy()
    for c in cols:
        X[c] = pd.to_numeric(X[c], errors="coerce").replace([np.inf, -np.inf], np.nan)
        X[c] = X[c].fillna(0).astype(int) if c == "overload_flag" else X[c].fillna(0.0)
    return X


def experiment_ttf(cpu):
    """A) p10 vs p50 TTF alarm on real data, best (quantile,k) chosen on validation."""
    from src.advisor.forecast import (build_temporal_features, add_time_to_failure_target,
                                      TimeToFailureForecaster, TTF_TARGET_COL)
    drop = [c for c in ["_train", "_val", "_test", "_final_train"] + MEM_FEATS
            if c in cpu.columns]
    work, feats = build_temporal_features(cpu.drop(columns=drop, errors="ignore"))
    work = add_time_to_failure_target(work)
    ts = pd.to_numeric(work["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    work["_train"] = ts < (q_train - purge)
    work["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    work["_test"] = ts >= q_test
    tr = work[work["_train"]]
    if len(tr) > TTF_TRAIN_CAP:
        tr = tr.sample(TTF_TRAIN_CAP, random_state=42)
    fc = TimeToFailureForecaster().fit(tr, tr[TTF_TARGET_COL], feats)

    KS = (0.5, 1, 2, 3, 5, 8, 10)

    def block(mask):
        blk = work[mask]
        q = fc.predict_quantiles(blk)
        y = blk[TARGET].fillna(0).astype(int).to_numpy()
        ttf_true = blk[TTF_TARGET_COL].to_numpy()
        cand = {}
        for stat in ("p50", "p10"):
            for k in KS:
                cand[f"{stat}<={k}"] = cm(y, (q[stat] <= k).astype(int))
        return blk, y, ttf_true, q, cand

    _, yva, _, _, val_cand = block(work["_val"])
    best_rule = max(val_cand, key=lambda r: val_cand[r]["f1"])
    blk_te, yte, ttf_te, q, test_cand = block(work["_test"])
    fail = yte == 1
    mae_p50 = float(np.mean(np.abs(q["p50"][fail] - ttf_te[fail]))) if fail.any() else float("nan")
    mae_p10 = float(np.mean(np.abs(q["p10"][fail] - ttf_te[fail]))) if fail.any() else float("nan")
    cov = float(np.mean((q["p10"] <= ttf_te) & (ttf_te <= q["p90"])))
    pct = lambda a: {p: round(float(np.percentile(a, p)), 3) for p in (5, 50, 95)}
    med_ttf = float(work.loc[work["_train"], TTF_TARGET_COL].median())

    best_stat, best_k = best_rule.split("<=")
    best_k = float(best_k)
    best_p50 = max([f"p50<={k}" for k in KS], key=lambda r: val_cand[r]["f1"])
    best_p10 = max([f"p10<={k}" for k in KS], key=lambda r: val_cand[r]["f1"])
    return {"chosen_rule": f"{best_stat} <= {best_k} min (best validation F1)",
            "validation_f1_by_rule": {r: val_cand[r]["f1"] for r in val_cand},
            "test_at_chosen_rule": test_cand[best_rule],
            "best_p50_rule": {"rule": best_p50, "val_f1": val_cand[best_p50]["f1"], "test": test_cand[best_p50]},
            "best_p10_rule": {"rule": best_p10, "val_f1": val_cand[best_p10]["f1"], "test": test_cand[best_p10]},
            "alarms_raised_on_test": int((q[best_stat] <= best_k).sum()),
            "ttf_mae_p50_min": round(mae_p50, 3), "ttf_mae_p10_min": round(mae_p10, 3),
            "p10_p90_coverage": round(cov, 4),
            "p50_percentiles_on_test": pct(q["p50"]), "p10_percentiles_on_test": pct(q["p10"]),
            "fraction_p50_at_cap_30": round(float(np.mean(q["p50"] >= 29.999)), 4),
            "train_median_ttf_min": round(med_ttf, 3), "n_test": int(len(blk_te))}


def experiment_memory(cpu, mem, merged):
    """B) CPU-only vs CPU+memory classifier on the same split."""
    # memory match rate: merged rows whose memory is non-default
    matched = int((merged["memory_prob"].fillna(0) > 0).sum())
    df, split = add_split_masks(merged)
    ext_cols = COMP2_CPU_FEATURE_COLUMNS + [c for c in MEM_FEATS if c in df.columns]
    ytr = df.loc[df["_train"], TARGET].astype(int)
    yva = df.loc[df["_val"], TARGET].astype(int)
    yte = df.loc[df["_test"], TARGET].astype(int)
    out = {"memory_matched_rows": matched, "memory_match_rate": round(matched / len(df), 5),
           "services_comp2": int(df["service_name"].nunique()),
           "services_with_memory": int(mem["service_name"].nunique()) if mem is not None else 0,
           "feature_sets": {}}
    for name, cols in {"cpu_only": COMP2_CPU_FEATURE_COLUMNS, "cpu_plus_memory": ext_cols}.items():
        Xtr, Xva, Xte = matrix(df[df["_train"]], cols), matrix(df[df["_val"]], cols), matrix(df[df["_test"]], cols)
        m = ExtraTreesClassifier(n_estimators=300, min_samples_leaf=2, max_features="sqrt",
                                 random_state=42, n_jobs=-1).fit(Xtr, ytr)
        vp = m.predict_proba(Xva)[:, 1]
        thr = choose_threshold(yva, vp)
        tp_ = m.predict_proba(Xte)[:, 1]
        out["feature_sets"][name] = {"n_features": len(cols), "val_chosen_threshold": thr,
                                     "val_metrics": cm(yva, vp >= thr), "val_auc": auc(yva, vp),
                                     "test_at_val_threshold": cm(yte, tp_ >= thr), "test_auc": auc(yte, tp_)}
    return out


def main():
    t0 = time.time()
    logging.basicConfig(level=logging.WARNING)
    cpu = load_cpu_features(DEFAULT_COMP2_CSV, lead_time_minutes=5)
    mem = load_memory_predictions(DEFAULT_COMP3_CSV)
    merged = merge_datasets(cpu, mem)
    summary = {"data_source": "REAL Component 2/3 (final_research_dataset.csv + MUP memory_predictions.csv)",
               "run_dir": RUN_DIR, "generated": STAMP,
               "dataset": {"labeled_rows": int(len(cpu)),
                           "imminent_positive": int(cpu[TARGET].sum()),
                           "imminent_positive_rate": round(float(cpu[TARGET].mean()), 4)},
               "protocol": {"train_fraction": TRAIN_FRACTION, "test_fraction": TEST_FRACTION,
                            "purge_minutes": PURGE_MIN,
                            "note": "selection on validation only; test touched once"}}

    summary["A_ttf_p10_vs_p50"] = experiment_ttf(cpu)
    print("[A] TTF:", json.dumps({k: v for k, v in summary["A_ttf_p10_vs_p50"].items()
                                   if k in ("chosen_rule", "test_at_chosen_rule", "alarms_raised_on_test")}, indent=2))
    summary["B_memory_merge"] = experiment_memory(cpu, mem, merged)
    print("[B] Memory:", json.dumps(summary["B_memory_merge"]["feature_sets"], indent=2))

    with open(os.path.join(RUN_DIR, "metrics_summary.json"), "w") as f:
        json.dump(summary, f, indent=2, default=float)
    with open(os.path.join(RUN_DIR, "settings.json"), "w") as f:
        json.dump({"data_source": "REAL", "split": summary["protocol"], "memory_features": MEM_FEATS,
                   "ttf_quantile_families": ["p50", "p10"], "ttf_candidate_k_min": [0.5, 1, 2, 3, 5, 8, 10],
                   "classifier": "ExtraTrees n=300 min_leaf=2 sqrt"}, f, indent=2)
    print(f"\nTotal time {time.time()-t0:.1f}s | artifacts in {RUN_DIR}")


if __name__ == "__main__":
    main()
