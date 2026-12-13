"""Follow-ups: valid /predict latency + TTF p50 spread (used by the report).

Fast: rebuilds the labeled frame once, reports TTF quantile spreads, then hits the
real POST /predict handler with a guaranteed-valid payload and reports status mix
and latency percentiles.

Usage:  python _ttf_latency_check.py
"""
import json
import time

import numpy as np
import pandas as pd

from src.ingestion import load_cpu_features, DEFAULT_COMP2_CSV
from src.advisor.forecast import (build_temporal_features, add_time_to_failure_target,
                                  TimeToFailureForecaster, TTF_TARGET_COL)

TARGET = "imminent_failure"
purge = 300


def ttf_spread():
    cpu = load_cpu_features(DEFAULT_COMP2_CSV, lead_time_minutes=5).reset_index(drop=True)
    work, feats = build_temporal_features(cpu)
    work = add_time_to_failure_target(work)
    ts = pd.to_numeric(work["timestamp"], errors="coerce")
    q_train, q_test = float(ts.quantile(0.65)), float(ts.quantile(0.80))
    train = work[ts < (q_train - purge)]
    test = work[ts >= q_test]
    if len(train) > 30000:
        train = train.sample(30000, random_state=42)
    fc = TimeToFailureForecaster().fit(train, train[TTF_TARGET_COL], feats)
    q = fc.predict_quantiles(test)
    y = test[TARGET].fillna(0).astype(int).to_numpy()
    ttf_true = test[TTF_TARGET_COL].to_numpy()
    pct = lambda a: {p: round(float(np.percentile(a, p)), 3) for p in (5, 25, 50, 75, 95)}
    fail = y == 1
    mae = float(np.mean(np.abs(q["p50"][fail] - ttf_true[fail]))) if fail.any() else float("nan")
    return {
        "n_test": int(len(test)),
        "p10_percentiles": pct(q["p10"]), "p50_percentiles": pct(q["p50"]), "p90_percentiles": pct(q["p90"]),
        "true_ttf_percentiles_on_failures": pct(ttf_true[fail]),
        "fraction_p50_at_cap_30": round(float(np.mean(q["p50"] >= 29.999)), 4),
        "ttf_mae_min_on_failures": round(mae, 3),
        "band_coverage": round(float(np.mean((q["p10"] <= ttf_true) & (ttf_true <= q["p90"]))), 4),
    }


def predict_latency():
    from fastapi.testclient import TestClient
    from src.api import app
    inner, outer, status = [], [], {}
    # Context-manager form fires the FastAPI 'startup' event so the trained model
    # is loaded; without it `model` stays None and every request returns 503.
    with TestClient(app) as client:
        base = {"service_name": "srv-probe", "project_id": "azure",
                "comp2_cpu": {"cpu_percent": 72.5, "cpu_velocity": 3.1, "cpu_trend_5min": 2.0,
                              "cpu_trend_10min": 1.5, "in_flight_queue": 40, "incoming_rate": 120,
                              "processing_rate": 90, "queue_growth_rate": 30, "overload_flag": 1,
                              "queue_pressure_index": 0.8},
                "comp3_memory": {"memory_prob": 0.1, "alert": "FALSE", "pred_label": "NORMAL"}}
        for i in range(300):
            if i < 5:
                continue  # warm-up
            t0 = time.perf_counter()
            r = client.post("/predict", json=base)
            outer.append((time.perf_counter() - t0) * 1000)
            status[r.status_code] = status.get(r.status_code, 0) + 1
            if r.status_code == 200:
                inner.append(r.json().get("latency_ms", np.nan))
    p = lambda a, x: round(float(np.percentile(a, x)), 3) if len(a) else None
    return {"n": 295, "status_counts": status,
            "handler_latency_ms_p50": p(inner, 50), "handler_latency_ms_p99": p(inner, 99),
            "roundtrip_latency_ms_p50": p(outer, 50), "roundtrip_latency_ms_p99": p(outer, 99)}


if __name__ == "__main__":
    import logging
    logging.disable(logging.INFO)
    out = {"ttf": ttf_spread(), "predict_latency": predict_latency()}
    print(json.dumps(out, indent=2))
    with open("outputs/_ttf_latency_check.json", "w") as f:
        json.dump(out, f, indent=2)
