# 7. Implementation and Application of Specialist Knowledge

This chapter shows how specialist concepts are translated into concrete design decisions, avoiding textbook description disconnected from the code.

## 7.1 Operating systems and CPU scheduling → metric choice
Because CPU contention is what produces user-visible degradation, the primary signal is **CPU utilisation** (`cpu_percent`). But instantaneous CPU alone is ambiguous — a saturated CPU that is *processing as fast as it receives* is healthy, whereas a lower CPU with a *growing backlog* is dangerous. Applying **queueing-theory** reasoning (arrival rate λ vs processing rate μ), the implementation therefore consumes ten features rather than CPU alone:

`cpu_percent, cpu_velocity, cpu_trend_5min, cpu_trend_10min, in_flight_queue, incoming_rate, processing_rate, queue_growth_rate, queue_pressure_index, overload_flag`

Derived features (`cpu_velocity`, `queue_growth_rate`) capture *rate of change*, aligning with the operational intuition that a spike's trajectory matters more than its snapshot value.

## 7.2 Defining the prediction target (reliability engineering)
The raw Component-2 export's `actual_failure` signal is normalized to
`ground_truth_failure`. To turn *reactive* detection into *proactive*
anticipation, `add_lead_time_labels()` marks a row positive when a failure is
active or occurs within the next five minutes of timestamped observations.
Labels are computed per service, not by a fixed number of rows; trailing rows
without a complete future window are excluded.

## 7.3 Data processing and leakage prevention (data science)
Ingestion first recovers an invalid `cpu_velocity` value from the immediately
preceding CPU sample for that service, where a valid time difference is
available. This is causal: no later observation is used. Remaining missing
continuous telemetry has a neutral zero fallback; missing labels are rejected.
`get_features_and_target()` filters the frame to exactly the ten Component-2
columns. Component-3 memory fields are structurally excluded from the feature
matrix. The specialist rationale: a memory prediction may itself encode
near-future failure information, so admitting it as a CPU-classifier input
would create **target leakage** and inflate apparent skill. Memory is instead
used only in the downstream decision matrix.

## 7.4 Model training and temporal validation (ML engineering)
The current classifier is ExtraTrees (150 trees, `min_samples_leaf=2`,
`max_features="sqrt"`, unweighted class probabilities). An exploratory
chronological comparison showed higher precision and lower FAR than the prior
Random Forest at the fixed 0.60 threshold, at the cost of recall. This model
choice still requires confirmation on new data because the final block was
inspected during candidate comparison. The standard pipeline includes
Leave-One-Project-Out evaluation; a separate chronological
holdout is also used when the question is performance on later observations.
The latter reserves an earlier validation interval for threshold selection,
purges five minutes at split boundaries to avoid forward-label overlap, then
scores once on the untouched final time block.

## 7.5 Inference-time behaviour
At inference the model uses `n_jobs=1` to avoid worker-pool overhead on single-row/streaming calls. The CPU alarm threshold is 0.60 and the memory alarm threshold 0.70, forming a deterministic dual-channel matrix; a gray zone (0.45–0.65) flags human review. These thresholds are **operating choices**, not scientific constants, and are examined by threshold sweep in Chapter 8.

## 7.6 Decision-support implementation
- **TTF forecaster** (`forecast.py`): XGBoost quantile regression on lag/rolling features derived from Component-2 only; target capped at 30 minutes. Where no recent history is supplied, a documented risk-to-time *proxy* is used rather than a genuine forecast.
- **Cost policy** (`policy.py`): scores candidate actions (NO_ACTION, LOAD_SHEDDING, SCALE_OUT, PROACTIVE_RESTART, CRITICAL_RESTART_AND_REROUTE) using *assumed* failure/disruption costs and whether an action can finish before the estimated failure. "Expected cost" is a coded score, **not** a monetary figure.
- **Prioritisation / cascade grouping / drift**: implemented as modules; fleet-ranking is not exposed as a REST endpoint (labelled accordingly).

## 7.7 What is *not* implemented
The mitigation module constructs Envoy/Kubernetes command strings and a per-service cooldown but **does not connect to or change any cluster**. This keeps the specialist knowledge (scheduling, queueing, reliability) honest: the system informs a human decision rather than pretending to be a self-healing platform.
