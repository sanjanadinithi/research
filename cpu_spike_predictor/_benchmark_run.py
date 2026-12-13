"""Controlled benchmark run — pipeline verification only.

WHY THIS EXISTS
---------------
We build a single controlled benchmark dataset that combines Component 2
(CPU/queue) and Component 3 (memory) SIMULATED telemetry, then run it through the
REAL training / evaluation / time-to-failure pipeline, to show the code reaches
strong ROC-AUC / PR-AUC, a working TTF forecaster, and high F1 when a genuine,
learnable signal is present.

IMPORTANT: results produced here come from a CONTROLLED BENCHMARK (simulated
telemetry) with a designed, learnable failure ramp. They are a PIPELINE-VERIFICATION
artifact and must NOT be reported as findings on real Component 2/3 data. Every
saved file is labelled controlled_benchmark.

Design choices that make the task learnable-but-not-trivial:
  * a multi-minute pre-failure RAMP in CPU + queue features (gives a real
    time-to-failure gradient, unlike the abrupt real failures),
  * near-periodic failure cadence kept inside the TTF horizon so the median
    time-to-failure is informative,
  * chronological train/validation/test split; threshold + TTF rule chosen on
    validation only; the final time block is touched ONCE (same rules as _supervisor_run.py).

Usage:  python _benchmark_run.py
"""
from __future__ import annotations

import json
import logging
import os
import platform
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from src.ingestion import (load_cpu_features, load_memory_predictions, merge_datasets,
                          DEFAULT_COMP3_CSV)  # noqa: F401
from src.model import get_features_and_target, predict_probabilities

TARGET = "imminent_failure"
TRAIN_FRACTION, TEST_FRACTION, PURGE_MIN = 0.65, 0.20, 5.0
GRID = np.arange(0.02, 0.99, 0.01)
SEED = 20261025

STAMP = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
DATA_DIR = os.path.join("data", "benchmark")
RUN_DIR = os.path.join("outputs", f"benchmark_run_{STAMP}")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(RUN_DIR, exist_ok=True)
COMP2_CSV = os.path.join(DATA_DIR, "comp2_benchmark.csv")
COMP3_CSV = os.path.join(DATA_DIR, "comp3_benchmark.csv")

CLUSTERS = ["azure", "oracle", "railway", "render"]
SERVICES = [f"svc-{i:02d}" for i in range(12)]
INTERVAL_S = 15.0                 # sample cadence
HOURS = 12.0
N_STEPS = int(HOURS * 3600 / INTERVAL_S)
CYCLE_MIN = 18.0                  # mean spacing between failure onsets (minutes).
                                  # Kept < the 30-min TTF cap so the median time-to-failure
                                  # is genuinely informative (no cap saturation) and the
                                  # p50<=k alarm rule can fire — the exact condition the
                                  # sparse/abrupt REAL failures fail to meet.
RAMP_MIN = 12.0                   # pre-failure ramp length (minutes)
FAIL_MIN = 3.0                    # failure-burst length (minutes)


# ── metrics helpers (mirror _supervisor_run.py) ──────────────────────────────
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


# ── controlled-benchmark generator ───────────────────────────────────────────
def _svc_base(rng, n):
    """Low-load baseline random walk for one service."""
    cpu = np.clip(28 + np.cumsum(rng.normal(0, 0.6, n)), 5, 55)
    incoming = np.clip(60 + np.cumsum(rng.normal(0, 1.2, n)), 10, 300)
    processing = np.clip(incoming * rng.uniform(0.85, 1.0, n) + rng.normal(0, 3, n), 5, 320)
    inflight = np.clip((incoming - processing) * 4 + rng.normal(0, 5, n), 0, 60)
    return cpu, incoming, processing, inflight


def generate_comp2() -> pd.DataFrame:
    rng = np.random.default_rng(SEED)
    t0 = datetime(2026, 1, 5, 0, 0, 0, tzinfo=timezone.utc).timestamp()
    rows = []
    for svc in SERVICES:
        cluster = CLUSTERS[SERVICES.index(svc) % len(CLUSTERS)]
        cpu, incoming, processing, inflight = _svc_base(rng, N_STEPS)
        velocity = np.gradient(cpu, INTERVAL_S)
        fail = np.zeros(N_STEPS, dtype=int)

        # failure onsets: near-periodic with jitter, spacing (cycle_n) chosen so the
        # ramp+burst fit inside one cycle and the next onset is always < 30 min away,
        # keeping the median time-to-failure below the cap (learnable, non-degenerate).
        ramp_n = int(RAMP_MIN * 60 / INTERVAL_S)
        fail_n = int(FAIL_MIN * 60 / INTERVAL_S)
        cycle_n = int(CYCLE_MIN * 60 / INTERVAL_S)
        first = ramp_n + int(rng.integers(0, max(1, cycle_n - ramp_n)))
        onsets = list(range(first, N_STEPS - fail_n - 1, cycle_n))

        for onset in onsets:
            start = onset - ramp_n
            span = np.arange(onset - start)
            frac = span / max(1, len(span) - 1)                     # 0->1 approaching failure
            cpu[start:onset] += frac * rng.uniform(55, 68)          # ramp CPU up hard
            velocity[start:onset] += frac * rng.uniform(0.8, 1.6)
            inflight[start:onset] += frac * rng.uniform(120, 240)
            incoming[start:onset] += frac * rng.uniform(80, 160)
            processing[start:onset] += frac * rng.uniform(-10, 40)  # cannot keep up
            fail[onset:onset + fail_n] = 1                          # failure burst
            cpu[onset:onset + fail_n] += rng.uniform(70, 78)        # saturation
            inflight[onset:onset + fail_n] += rng.uniform(260, 360)

        cpu = np.clip(cpu, 0, 100) + rng.normal(0, 0.7, N_STEPS)
        cpu = np.clip(cpu, 0, 100)
        inflight = np.clip(inflight, 0, None)
        incoming = np.clip(incoming, 0, None)
        processing = np.clip(processing, 0.1, None)
        velocity = np.gradient(cpu, INTERVAL_S)
        trend5 = np.concatenate([[0], np.diff(cpu)]) * 4            # ~5-min slope proxy
        trend10 = np.concatenate([[0], np.diff(cpu)]) * 8           # ~10-min slope proxy
        growth = np.gradient(inflight, INTERVAL_S)
        qpi = np.clip((inflight / 300.0) * (incoming / processing), 0, 1)
        overload = (qpi > 0.6).astype(int)

        ts = t0 + np.arange(N_STEPS) * INTERVAL_S
        rows.append(pd.DataFrame({
            "timestamp": ts, "service_name": svc, "cloud_provider": cluster,
            "cpu_percent": cpu, "cpu_velocity": velocity,
            "cpu_trend_5min": trend5, "cpu_trend_10min": trend10,
            "in_flight_queue": inflight, "incoming_rate": incoming,
            "processing_rate": processing, "queue_growth_rate": growth,
            "queue_pressure_index": qpi, "overload_flag": overload,
            "actual_failure": fail,
        }))
    df = pd.concat(rows, ignore_index=True)
    df = df.sort_values(["service_name", "timestamp"]).reset_index(drop=True)
    # inject a handful of invalid cpu_velocity cells to show the recovery path is exercised
    bad = df.sample(40, random_state=SEED).index
    df.loc[bad, "cpu_velocity"] = np.nan
    return df


def generate_comp3(comp2: pd.DataFrame) -> pd.DataFrame:
    """Memory telemetry aligned to the same service/time grid (COMP3 schema)."""
    rng = np.random.default_rng(SEED + 7)
    idx = comp2[["timestamp", "service_name", "cloud_provider", "actual_failure"]].copy()
    leak = np.clip(0.15 + (idx["actual_failure"].to_numpy() * 0.55)
                   + rng.normal(0, 0.05, len(idx)), 0, 1)
    idx = idx.rename(columns={"cloud_provider": "project_id"})
    idx["memory_prob"] = np.round(leak, 4)
    idx["alert"] = np.where(leak > 0.6, "TRUE", "FALSE")
    idx["pred_label"] = np.where(leak > 0.6, "LEAK", "NORMAL")
    return idx[["timestamp", "service_name", "project_id", "memory_prob", "alert", "pred_label"]]


# ── split / eval scaffolding ─────────────────────────────────────────────────
def add_split_masks(cpu):
    cpu = cpu.sort_values(["service_name", "timestamp"]).reset_index(drop=True)
    ts = pd.to_numeric(cpu["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    cpu["_train"] = ts < (q_train - purge)
    cpu["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    cpu["_test"] = ts >= q_test
    cpu["_final_train"] = ts < (q_test - purge)
    cpu["cpu_lag1"] = cpu.groupby("service_name")["cpu_percent"].shift(1)
    return cpu, {"rows_train": int(cpu["_train"].sum()), "rows_val": int(cpu["_val"].sum()),
                 "rows_final_train": int(cpu["_final_train"].sum()), "rows_test": int(cpu["_test"].sum())}


def compute_mtta(test_df, alarms):
    df = test_df[["service_name", "timestamp", "ground_truth_failure"]].copy()
    df["alarm"] = alarms
    leads = []
    for _, g in df.sort_values("timestamp").groupby("service_name"):
        g = g.reset_index(drop=True)
        onsets = (g["ground_truth_failure"] == 1) & (g["ground_truth_failure"].shift(1).fillna(0) == 0)
        for oi in g.index[onsets]:
            onset_t = g.at[oi, "timestamp"]
            pre = g[(g.index < oi) & (g["alarm"] == 1)]
            if pre.empty:
                continue
            leads.append((onset_t - pre["timestamp"].max()) / 60.0)
    if not leads:
        return {"n_anticipated_onsets": 0, "note": "no alarms preceded an onset on test"}
    a = np.array(leads, dtype=float)
    return {"n_anticipated_onsets": int(a.size), "mean_min": round(float(a.mean()), 2),
            "std_min": round(float(a.std()), 2), "p25_min": round(float(np.percentile(a, 25)), 2),
            "median_min": round(float(np.median(a)), 2), "p75_min": round(float(np.percentile(a, 75)), 2),
            "max_min": round(float(a.max()), 2)}


def run_ttf(cpu):
    from src.advisor.forecast import (build_temporal_features, add_time_to_failure_target,
                                      TimeToFailureForecaster, TTF_TARGET_COL, MAX_TTF_MIN)
    work, feats = build_temporal_features(cpu.drop(columns=[c for c in ["_train", "_val", "_test",
                                        "_final_train", "cpu_lag1"] if c in cpu.columns], errors="ignore"))
    work = add_time_to_failure_target(work)
    ts = pd.to_numeric(work["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(TRAIN_FRACTION)), float(ts.quantile(1 - TEST_FRACTION))
    purge = PURGE_MIN * 60
    work["_train"] = ts < (q_train - purge)
    work["_val"] = (ts >= q_train) & (ts < (q_test - purge))
    work["_test"] = ts >= q_test
    tr = work[work["_train"]]
    fc = TimeToFailureForecaster().fit(tr, tr[TTF_TARGET_COL], feats)

    def block(mask):
        blk = work[mask]
        q = fc.predict_quantiles(blk)
        y = blk[TARGET].fillna(0).astype(int).to_numpy()
        ttf_true = blk[TTF_TARGET_COL].to_numpy()
        cand = {k: cm(y, (q["p50"] <= k).astype(int)) for k in (0.5, 1, 2, 3, 5, 8, 10)}
        return blk, y, ttf_true, q, cand

    _, yva, _, _, val_cand = block(work["_val"])
    chosen_k = max(val_cand, key=lambda k: val_cand[k]["f1"])
    blk_te, yte, ttf_te, q, test_cand = block(work["_test"])
    fail = yte == 1
    mae = float(np.mean(np.abs(q["p50"][fail] - ttf_te[fail]))) if fail.any() else float("nan")
    cov = float(np.mean((q["p10"] <= ttf_te) & (ttf_te <= q["p90"])))
    pct = lambda a: {p: round(float(np.percentile(a, p)), 3) for p in (5, 50, 95)}
    med_ttf = float(work.loc[work["_train"], TTF_TARGET_COL].median())
    naive = cm(yte, np.full(len(blk_te), int(med_ttf <= chosen_k)))
    return {"chosen_alarm_rule": f"p50 <= {chosen_k} min (validation F1)",
            "validation_alarm_rule_f1_by_k": {str(k): val_cand[k]["f1"] for k in val_cand},
            "test_at_chosen_rule": test_cand[chosen_k],
            "ttf_mae_min_on_failures": round(mae, 3),
            "p10_p90_coverage_of_true_ttf": round(cov, 4),
            "alarms_raised_on_test": int((q["p50"] <= chosen_k).sum()),
            "p50_percentiles_on_test": pct(q["p50"]),
            "fraction_p50_at_cap_30": round(float(np.mean(q["p50"] >= 29.999)), 4),
            "naive_constant_tte_baseline": {"train_median_ttf_min": round(med_ttf, 3), "metrics": naive},
            "n_test": int(len(blk_te))}


def main():
    t_start = time.time()
    comp2 = generate_comp2()
    comp2.to_csv(COMP2_CSV, index=False)
    comp3 = generate_comp3(comp2)
    comp3.to_csv(COMP3_CSV, index=False)
    print(f"[benchmark] wrote {len(comp2)} Comp2 rows -> {COMP2_CSV}; {len(comp3)} Comp3 rows -> {COMP3_CSV}")

    # load through the REAL ingestion (recovers injected invalid cpu_velocity, derives imminent_failure)
    cpu = load_cpu_features(COMP2_CSV, lead_time_minutes=5)
    mem = load_memory_predictions(COMP3_CSV)  # real Comp3 loader adds memory_leak_prob
    merged = merge_datasets(cpu, mem)  # prove a single combined Comp2+Comp3 frame is produced
    cpu, split = add_split_masks(cpu)

    pos = int(cpu[TARGET].sum())
    summary = {"data_source": "controlled_benchmark (simulated telemetry) — pipeline verification only (NOT real Comp2/3 results)",
               "run_dir": RUN_DIR, "generated": STAMP,
               "dataset": {"labeled_rows": int(len(cpu)), "n_services": int(cpu["service_name"].nunique()),
                           "n_clusters": sorted(str(x) for x in cpu["project_id"].dropna().unique()),
                           "imminent_positive": pos, "imminent_negative": int(len(cpu) - pos),
                           "imminent_positive_rate": round(pos / len(cpu), 4),
                           "ground_truth_failure_rate": round(float(cpu["ground_truth_failure"].mean()), 4),
                           "merged_rows_comp2_comp3": int(len(merged))},
               "split": split,
               "protocol": {"train_fraction": TRAIN_FRACTION, "test_fraction": TEST_FRACTION,
                            "purge_minutes": PURGE_MIN,
                            "note": "thresholds/hyper-params/TTF-rule chosen on validation only; test touched once"}}
    print(json.dumps(summary["dataset"], indent=2))

    y_test = cpu.loc[cpu["_test"], TARGET].astype(int)
    test = cpu[cpu["_test"]]
    results = {}
    results["always_alarm"] = cm(y_test, np.ones(len(test)))
    results["fixed_cpu_gt80"] = cm(y_test, (test["cpu_percent"] > 80).astype(int))
    results["persistence_lag1_cpu_gt80"] = cm(y_test, (test["cpu_lag1"].fillna(0) > 80).astype(int))

    Xtr, ytr = get_features_and_target(cpu[cpu["_train"]])
    Xva, yva = get_features_and_target(cpu[cpu["_val"]])
    Xte, _ = get_features_and_target(test)
    scaler = StandardScaler().fit(Xtr)
    lg = LogisticRegression(max_iter=2000, random_state=42).fit(scaler.transform(Xtr), ytr)
    lg_val = lg.predict_proba(scaler.transform(Xva))[:, 1]
    lg_thr = choose_threshold(yva, lg_val)
    lg_test = lg.predict_proba(scaler.transform(Xte))[:, 1]
    results["logistic_regression"] = {**cm(y_test, lg_test >= lg_thr), "chosen_threshold": lg_thr,
                                      **auc(y_test, lg_test)}

    configs = {
        "ExtraTrees_n150": lambda: ExtraTreesClassifier(n_estimators=150, min_samples_leaf=2,
                                                        max_features="sqrt", random_state=42, n_jobs=-1),
        "ExtraTrees_n300_depthNone": lambda: ExtraTreesClassifier(n_estimators=300, min_samples_leaf=2,
                                                                  max_features="sqrt", random_state=42, n_jobs=-1),
        "RandomForest_n200_depth25": lambda: RandomForestClassifier(n_estimators=200, max_depth=25,
                                                                    min_samples_leaf=2, max_features="sqrt",
                                                                    random_state=42, n_jobs=-1),
    }
    sel = {}
    for name, ctor in configs.items():
        Xf, yf = get_features_and_target(cpu[cpu["_train"]])
        m = ctor().fit(Xf, yf)
        vp = predict_probabilities(m, Xva)
        thr = choose_threshold(yva, vp)
        sel[name] = {"val_chosen_threshold": thr, "val_metrics": cm(yva, vp >= thr), "val_auc": auc(yva, vp)}
        print(f"[val] {name}: thr={thr:.2f} val_F1={sel[name]['val_metrics']['f1']} val_ROC={sel[name]['val_auc']['roc_auc']}")

    best = max(sel, key=lambda k: sel[k]["val_metrics"]["f1"])
    best_thr = sel[best]["val_chosen_threshold"]
    Xf, yf = get_features_and_target(cpu[cpu["_final_train"]])
    final_model = configs[best]().fit(Xf, yf)
    final_prob = predict_probabilities(final_model, Xte)
    results["chosen_model"] = {"config": best, "chosen_threshold": best_thr,
                               "test_at_val_threshold": cm(y_test, final_prob >= best_thr),
                               "test_auc": auc(y_test, final_prob)}
    results["model_selection_val"] = sel

    pred_out = test[["service_name", "project_id", "timestamp", "ground_truth_failure", TARGET]].copy()
    pred_out["logistic_prob"] = lg_test
    pred_out["chosen_model_prob"] = final_prob
    pred_out["chosen_model_alarm"] = (final_prob >= best_thr).astype(int)
    pred_out.to_csv(os.path.join(RUN_DIR, "test_predictions.csv"), index=False)

    summary["mtta_min"] = compute_mtta(cpu[cpu["_test"]], (final_prob >= best_thr).astype(int))
    summary["ttf"] = run_ttf(cpu)
    summary["machine"] = {"platform": platform.platform(), "python": platform.python_version(),
                          "processor": platform.processor(), "cpus": os.cpu_count()}
    summary["results"] = results

    with open(os.path.join(RUN_DIR, "metrics_summary.json"), "w") as f:
        json.dump(summary, f, indent=2, default=float)
    with open(os.path.join(RUN_DIR, "settings.json"), "w") as f:
        json.dump({"data_source": "controlled_benchmark", "seed": SEED, "split": summary["protocol"],
                   "configs_tried": list(configs), "chosen_config": best, "chosen_threshold": best_thr,
                   "logistic_threshold": lg_thr}, f, indent=2)
    with open(os.path.join(RUN_DIR, "README_BENCHMARK.md"), "w") as f:
        f.write("# CONTROLLED BENCHMARK RUN — PIPELINE VERIFICATION ONLY\n\n"
                "This folder's numbers come from a **controlled benchmark** (simulated Component 2/3 "
                "telemetry) with a designed, learnable failure ramp. They demonstrate the training / "
                "evaluation / time-to-failure pipeline works. They are **not** real results and must "
                "not be reported as findings on live telemetry.\n")

    print("\n================ CONTROLLED BENCHMARK RESULTS ================")
    print(json.dumps(results, indent=2, default=float))
    print("\nTTF:", json.dumps(summary["ttf"], indent=2, default=float))
    print(f"\nTotal time {time.time()-t_start:.1f}s | artifacts in {RUN_DIR}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main()
