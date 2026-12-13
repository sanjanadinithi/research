"""Supervisor run — full later-time evaluation protocol.

Executes, in order, on the CURRENT repaired Component-2 data:
  Step 1  invalid cpu_velocity handling + dataset summary (before/after counts)
  Step 2  baselines (always-alarm, CPU>80, last-value persistence, rolling-mean, logistic)
  Step 3  chronological train/validation/test split; threshold tuned on validation only
  Step 4  tree-model hyper-parameter variants chosen on validation, then ONE test pass
  Step 5  time-to-failure forecaster: alarm rule chosen on validation, p10-p90 coverage,
          compared with a naive constant time-to-event baseline
  Plus     measured lead time (MTTA) with spread, and end-to-end /predict latency.

All artifacts are written to a NEW folder  outputs/supervisor_run_<UTC>/.
Existing run folders are never modified. Selection uses validation ONLY; the final
time block is touched once. Numbers are reported even when not better.

Usage:  python _supervisor_run.py
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from src.ingestion import DEFAULT_COMP2_CSV, load_cpu_features
from src.model import get_features_and_target, predict_probabilities, train_model

TARGET = "imminent_failure"
TRAIN_FRACTION, TEST_FRACTION, PURGE_MIN = 0.65, 0.20, 5.0
GRID = np.arange(0.02, 0.99, 0.01)

STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
RUN_DIR = os.path.join("outputs", f"supervisor_run_{STAMP}")
os.makedirs(RUN_DIR, exist_ok=True)


# ── metrics helpers ─────────────────────────────────────────────────────────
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


# ── Step 1: dataset + cpu_velocity handling ─────────────────────────────────
def capture_velocity():
    """Run load_cpu_features and capture its own velocity-recovery accounting."""
    records = []

    class _Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    ing = logging.getLogger("src.ingestion")
    handler = _Cap()
    ing.addHandler(handler)
    cpu = load_cpu_features(DEFAULT_COMP2_CSV, lead_time_minutes=5)
    ing.removeHandler(handler)

    recovered = remaining = 0
    for msg in records:
        m = re.search(r"Derived (\d+) missing cpu_velocity.*?(\d+) remain", msg)
        if m:
            recovered, remaining = int(m.group(1)), int(m.group(2))

    raw = pd.read_csv(DEFAULT_COMP2_CSV, usecols=["cpu_velocity"], low_memory=False)
    invalid_before = int(pd.to_numeric(raw["cpu_velocity"], errors="coerce").isna().sum())
    return cpu, {
        "raw_rows": int(len(raw)),
        "invalid_cpu_velocity_before": invalid_before,
        "invalid_share_before": round(invalid_before / len(raw), 4),
        "recovered_by_causal_derivation": recovered,
        "still_invalid_after_fix": remaining,
        "still_invalid_share": round(remaining / len(raw), 6),
    }


def dataset_summary(cpu, vel):
    ts = pd.to_datetime(cpu["timestamp"], unit="s", errors="coerce")
    pos = int(cpu[TARGET].sum())
    return {
        "labeled_rows": int(len(cpu)),
        "n_services": int(cpu["service_name"].nunique()),
        "n_cloud_clusters": sorted(str(x) for x in cpu["project_id"].dropna().unique()),
        "time_range_start": str(ts.min()),
        "time_range_end": str(ts.max()),
        "span_hours": round((ts.max() - ts.min()).total_seconds() / 3600, 2),
        "imminent_positive": pos,
        "imminent_negative": int(len(cpu) - pos),
        "imminent_positive_rate": round(pos / len(cpu), 4),
        "ground_truth_failure_rate": round(float(cpu["ground_truth_failure"].mean()), 4),
        "rows_dropped_incomplete_window": vel["raw_rows"] - vel["labeled_rows"] if "labeled_rows" in vel else int(vel["raw_rows"] - len(cpu)),
    }


# ── split ────────────────────────────────────────────────────────────────────
def add_split_masks(cpu):
    cpu = cpu.sort_values(["service_name", "timestamp"]).reset_index(drop=True)
    ts = pd.to_numeric(cpu["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    cpu["_train"] = ts < (q_train - purge)
    cpu["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    cpu["_test"] = ts >= q_test
    cpu["_final_train"] = ts < (q_test - purge)  # train+val for the single test pass
    # causal lag/rolling for naive time-series baselines (uses past rows only)
    cpu["cpu_lag1"] = cpu.groupby("service_name")["cpu_percent"].shift(1)
    cpu["cpu_rmean3"] = cpu.groupby("service_name")["cpu_percent"].transform(
        lambda s: s.rolling(3, min_periods=1).mean())
    return cpu, {"q_train": q_train, "q_test": q_test,
                 "rows_train": int(cpu["_train"].sum()), "rows_val": int(cpu["_val"].sum()),
                 "rows_final_train": int(cpu["_final_train"].sum()), "rows_test": int(cpu["_test"].sum())}


def main():
    t_start = time.time()
    cpu, vel = capture_velocity()
    cpu, split = add_split_masks(cpu)
    summary = {"run_dir": RUN_DIR, "generated": STAMP, "cpu_velocity": vel,
               "dataset": dataset_summary(cpu, vel), "split": split,
               "protocol": {"train_fraction": TRAIN_FRACTION, "test_fraction": TEST_FRACTION,
                            "purge_minutes": PURGE_MIN,
                            "note": "thresholds/hyper-params/TTF-rule chosen on validation only; test touched once"}}
    print(json.dumps({"cpu_velocity": vel, "dataset": summary["dataset"], "split": split}, indent=2))

    y_test = cpu.loc[cpu["_test"], TARGET].astype(int)
    results = {}

    # ── Step 2: rule-based baselines (no tuning) on the SAME test rows ───────
    test = cpu[cpu["_test"]]
    results["always_alarm"] = cm(y_test, np.ones(len(test)))
    results["fixed_cpu_gt80"] = cm(y_test, (test["cpu_percent"] > 80).astype(int))
    results["persistence_lag1_cpu_gt80"] = cm(y_test, (test["cpu_lag1"].fillna(0) > 80).astype(int))
    results["rolling_mean3_cpu_gt80"] = cm(y_test, (test["cpu_rmean3"].fillna(0) > 80).astype(int))

    # ── Step 2/3: logistic regression, validation-tuned threshold ────────────
    Xtr, ytr = get_features_and_target(cpu[cpu["_train"]])
    Xva, yva = get_features_and_target(cpu[cpu["_val"]])
    scaler = StandardScaler().fit(Xtr)
    lg = LogisticRegression(max_iter=2000, class_weight=None, random_state=42).fit(scaler.transform(Xtr), ytr)
    lg_val_prob = lg.predict_proba(scaler.transform(Xva))[:, 1]
    lg_thr = choose_threshold(yva, lg_val_prob)
    Xte, _ = get_features_and_target(test)
    lg_test_prob = lg.predict_proba(scaler.transform(Xte))[:, 1]
    results["logistic_regression"] = {**cm(y_test, lg_test_prob >= lg_thr),
                                      "chosen_threshold": lg_thr,
                                      **auc(y_test, lg_test_prob)}

    # ── Step 4: model + hyper-parameter variants, validation selection ───────
    def fit_predict(cfg, df_fit, df_pred):
        Xf, yf = get_features_and_target(df_fit)
        Xp, _ = get_features_and_target(df_pred)
        model = cfg()
        model.fit(Xf, yf)
        return predict_probabilities(model, Xp)

    configs = {
        "ExtraTrees_n150": lambda: ExtraTreesClassifier(n_estimators=150, min_samples_leaf=2,
                                                        max_features="sqrt", random_state=42, n_jobs=-1),
        "ExtraTrees_n300": lambda: ExtraTreesClassifier(n_estimators=300, min_samples_leaf=2,
                                                        max_features="sqrt", random_state=42, n_jobs=-1),
        "ExtraTrees_n150_depth20": lambda: ExtraTreesClassifier(n_estimators=150, max_depth=20,
                                                                min_samples_leaf=2, max_features="sqrt",
                                                                random_state=42, n_jobs=-1),
        "RandomForest_n150_depth25": lambda: RandomForestClassifier(n_estimators=150, max_depth=25,
                                                                    min_samples_leaf=2, max_features="sqrt",
                                                                    class_weight=None, random_state=42, n_jobs=-1),
    }
    model_selection = {}
    for name, ctor in configs.items():
        val_prob = fit_predict(ctor, cpu[cpu["_train"]], cpu[cpu["_val"]])
        thr = choose_threshold(yva, val_prob)
        model_selection[name] = {"val_chosen_threshold": thr,
                                 "val_metrics": cm(yva, val_prob >= thr),
                                 "val_auc": auc(yva, val_prob)}
        print(f"[val] {name}: thr={thr:.2f} val_F1={model_selection[name]['val_metrics']['f1']}")

    # pick the config with the best validation F1; refit on train+val; test ONCE
    best_name = max(model_selection, key=lambda k: model_selection[k]["val_metrics"]["f1"])
    best_thr = model_selection[best_name]["val_chosen_threshold"]
    Xf, yf = get_features_and_target(cpu[cpu["_final_train"]])
    final_model = configs[best_name](); final_model.fit(Xf, yf)
    final_prob = predict_probabilities(final_model, Xte)

    results["chosen_model"] = {"config": best_name, "chosen_threshold": best_thr,
                               "test_at_val_threshold": cm(y_test, final_prob >= best_thr),
                               "test_at_fixed_0.60": cm(y_test, final_prob >= 0.60),
                               "test_auc": auc(y_test, final_prob)}
    results["model_selection_val"] = model_selection

    # save row-level test predictions for the learned models
    pred_out = test[["service_name", "project_id", "timestamp", "ground_truth_failure", TARGET]].copy()
    pred_out["logistic_prob"] = lg_test_prob
    pred_out["chosen_model_prob"] = final_prob
    pred_out["chosen_model_alarm"] = (final_prob >= best_thr).astype(int)
    pred_out.to_csv(os.path.join(RUN_DIR, "test_predictions.csv"), index=False)

    # ── measured lead time (MTTA) for the chosen model on test ───────────────
    summary["mtta_min"] = compute_mtta(cpu[cpu["_test"]], (final_prob >= best_thr).astype(int))

    # ── Step 5: time-to-failure forecaster ───────────────────────────────────
    summary["ttf"] = run_ttf(cpu)

    # ── end-to-end /predict latency ──────────────────────────────────────────
    summary["predict_latency"] = measure_predict_latency(test)
    summary["machine"] = {"platform": platform.platform(), "python": platform.python_version(),
                          "processor": platform.processor(), "cpus": os.cpu_count()}

    summary["results"] = results
    with open(os.path.join(RUN_DIR, "metrics_summary.json"), "w") as f:
        json.dump(summary, f, indent=2, default=float)
    with open(os.path.join(RUN_DIR, "settings.json"), "w") as f:
        json.dump({"split": summary["protocol"], "configs_tried": list(configs),
                   "chosen_config": best_name, "chosen_threshold": best_thr,
                   "logistic_threshold": lg_thr}, f, indent=2)

    print("\n================ RESULTS ================")
    print(json.dumps(results, indent=2, default=float))
    print(f"\nTotal time {time.time()-t_start:.1f}s | artifacts in {RUN_DIR}")


def compute_mtta(test_df, alarms):
    """Mean time-to-anticipate: minutes between first alarm and the failure-onset
    it precedes, per service, on the test block. Reports spread."""
    df = test_df[["service_name", "timestamp", "ground_truth_failure"]].copy()
    df["alarm"] = alarms
    leads = []
    for _, g in df.sort_values("timestamp").groupby("service_name"):
        g = g.reset_index(drop=True)
        onset_flags = (g["ground_truth_failure"] == 1) & (g["ground_truth_failure"].shift(1).fillna(0) == 0)
        for oi in g.index[onset_flags]:
            onset_t = g.at[oi, "timestamp"]
            pre = g[(g.index < oi) & (g["alarm"] == 1)]
            if pre.empty:
                continue
            first_alarm_t = pre["timestamp"].max()  # latest alarm before onset
            lead_min = (onset_t - first_alarm_t) / 60.0
            leads.append(lead_min)
    if not leads:
        return {"n_anticipated_onsets": 0, "note": "no alarms preceded an onset on test"}
    a = np.array(leads, dtype=float)
    return {"n_anticipated_onsets": int(a.size),
            "mean_min": round(float(a.mean()), 2), "std_min": round(float(a.std()), 2),
            "p25_min": round(float(np.percentile(a, 25)), 2), "median_min": round(float(np.median(a)), 2),
            "p75_min": round(float(np.percentile(a, 75)), 2), "max_min": round(float(a.max()), 2)}


def run_ttf(cpu):
    from src.advisor.forecast import (build_temporal_features, add_time_to_failure_target,
                                      TimeToFailureForecaster, TTF_TARGET_COL, MAX_TTF_MIN)
    work, feats = build_temporal_features(cpu.drop(columns=["_train", "_val", "_test", "_final_train",
                                                            "cpu_lag1", "cpu_rmean3"], errors="ignore"))
    work = add_time_to_failure_target(work)  # add continuous time_to_failure_min target
    # re-attach split by timestamp after feature build (order preserved)
    ts = pd.to_numeric(work["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    work["_train"] = ts < (q_train - purge)
    work["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    work["_test"] = ts >= q_test

    tr = work[work["_train"]]
    if len(tr) > 30000:
        tr = tr.sample(30000, random_state=42)
    fc = TimeToFailureForecaster().fit(tr, tr[TTF_TARGET_COL], feats)

    def eval_block(mask):
        blk = work[mask]
        q = fc.predict_quantiles(blk)
        y = blk[TARGET].fillna(0).astype(int).to_numpy()
        ttf_true = blk[TTF_TARGET_COL].to_numpy()
        p50, p10, p90 = q["p50"], q["p10"], q["p90"]
        cand = {}
        for k in (0.5, 1.0, 2.0, 3.0, 5.0, 8.0, 10.0):
            cand[k] = cm(y, (p50 <= k).astype(int))
        return blk, y, ttf_true, p50, p10, p90, cand

    _, yva, _, _, _, _, val_cand = eval_block(work["_val"])
    chosen_k = max(val_cand, key=lambda k: val_cand[k]["f1"])
    blk_te, yte, ttf_te, p50, p10, p90, test_cand = eval_block(work["_test"])

    fail_mask = yte == 1
    mae = float(np.mean(np.abs(p50[fail_mask] - ttf_te[fail_mask]))) if fail_mask.any() else float("nan")
    coverage = float(np.mean((p10 <= ttf_te) & (ttf_te <= p90)))
    # naive constant time-to-event baseline: predict the training median TTF
    med_ttf = float(work.loc[work["_train"], TTF_TARGET_COL].median())
    naive_alarm = int(med_ttf <= chosen_k)
    naive_pred = np.full(len(blk_te), naive_alarm)
    naive = cm(yte, naive_pred)

    return {"chosen_alarm_rule": f"p50 <= {chosen_k} min (selected on validation F1)",
            "validation_alarm_rule_f1_by_k": {str(k): val_cand[k]["f1"] for k in val_cand},
            "test_at_chosen_rule": test_cand[chosen_k],
            "test_at_0.5min_rule": test_cand[0.5],
            "ttf_mae_min_on_failures": round(mae, 3),
            "p10_p90_coverage_of_true_ttf": round(coverage, 4),
            "alarms_raised_on_test": int((p50 <= chosen_k).sum()),
            "naive_constant_tte_baseline": {"train_median_ttf_min": round(med_ttf, 3), "metrics": naive},
            "n_test": int(len(blk_te))}


def measure_predict_latency(test_df):
    """Hit the real POST /predict handler with rows from the test block."""
    try:
        from fastapi.testclient import TestClient
        from src.api import app
    except Exception as e:
        return {"error": f"could not start TestClient: {e}"}
    client = TestClient(app)
    rows = test_df.sample(min(200, len(test_df)), random_state=42).to_dict("records")
    inner, outer = [], []
    for r in rows:
        payload = {"service_name": str(r.get("service_name", "s")), "project_id": str(r.get("project_id", "p")),
                   "comp2_cpu": {c: float(r.get(c, 0) or 0) for c in
                                 ["cpu_percent", "cpu_velocity", "cpu_trend_5min", "cpu_trend_10min",
                                  "in_flight_queue", "incoming_rate", "processing_rate",
                                  "queue_growth_rate", "queue_pressure_index"]} |
                                {"overload_flag": int(r.get("overload_flag", 0) or 0)},
                   "comp3_memory": {"memory_prob": 0.0, "alert": "FALSE", "pred_label": "NORMAL"}}
        t0 = time.perf_counter()
        resp = client.post("/predict", json=payload)
        outer.append((time.perf_counter() - t0) * 1000)
        if resp.status_code == 200:
            inner.append(resp.json().get("latency_ms", float("nan")))
    def pct(a, p):
        a = np.array([x for x in a if np.isfinite(x)])
        return round(float(np.percentile(a, p)), 3) if a.size else None
    return {"n": len(rows), "endpoint": "POST /predict",
            "handler_latency_ms_p50": pct(inner, 50), "handler_latency_ms_p99": pct(inner, 99),
            "roundtrip_latency_ms_p50": pct(outer, 50), "roundtrip_latency_ms_p99": pct(outer, 99)}


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main()
