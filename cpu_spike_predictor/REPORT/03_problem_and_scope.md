# 2. Problem Statement, Aim, Objectives and Scope

## 2.1 The operational problem
In microservice deployments, sudden CPU saturation produces queue growth, rising response times, resource contention and, ultimately, service instability. Conventional monitoring reacts *after* thresholds are breached. Operators therefore receive limited or no advance warning, and enterprise predictive tooling is often too heavy or costly for small and self-managed environments.

## 2.2 Knowledge gap
Existing research predicts either (a) a *future resource-usage value* (forecasting) or (b) *generic anomalies*. Comparatively less attention is given to a **lightweight, per-service, explainable early-warning classifier** that combines CPU **and queueing-theory** signals for a *specific* failure event, reports an honest uncertainty, and hands control to a human. This project positions itself in that gap. The gap is stated as a *differentiation*, not a claim that CPU-spike prediction is entirely new — Chapters 3 and 10 justify the differentiation against prior work and current products.

## 2.3 Problem statement
> Can a low-footprint, explainable classifier over CPU and queueing-theory telemetry provide an early, per-service warning of an imminent CPU-related failure, with acceptable false-alarm behaviour and sufficient lead time to support operator action?

## 2.4 Aim
To design, implement and critically evaluate a prototype that anticipates imminent CPU-related failure in microservices from queue-aware telemetry and supports human decision-making.

## 2.5 Measurable objectives
| ID | Objective | Status (2026-10-24) |
|---|---|---|
| O1 | Define a data-driven `imminent_failure` target over a forward window | **Implemented** (`src/ingestion.py`) |
| O2 | Train a tree-ensemble classifier using only the ten Component-2 CPU/queue features | **Implemented** (`src/model.py`; current model is ExtraTrees) |
| O3 | Evaluate generalisation with Leave-One-Project-Out and classification metrics against baselines | **Implemented; later-time test shows above-baseline signal on the available raw export, but remains provisional** (see Ch. 8) |
| O4 | Add time-to-failure estimation and ranked, cost-aware advisory actions | **Implemented** (`src/advisor/`) |
| O5 | Assess explainability and probability calibration | **Implemented, not validated** (coverage 0.42 vs 0.90 target) |
| O6 | Diagnose the data-quality conditions limiting performance | **Completed** (root-cause analysis, Ch. 8) |

## 2.6 Scope
**In scope:** the tree-ensemble failure classifier; the Decision Advisor (TTF, action ranking, drift, prioritisation, cascade grouping, briefs); the FastAPI service; the live CSV reader; offline LOPO evaluation; the reproducible diagnostics.

**Out of scope:** the internal design of Component 2 and Component 3 (only their outputs are consumed); real Kubernetes/Envoy remediation execution (commands are generated for illustration, never run); a production multi-tenant deployment.

## 2.7 Assumptions
- The target uses timestamped observations over a five-minute interval; sampling is irregular and can include gaps.
- CPU and memory risk channels are approximately independent for the decision matrix; real systems may violate this.
- The current raw export uses `actual_failure` for observed outcomes; schemas may differ across prepared and raw files.

## 2.8 Limitations (transparent)
- An exploratory later-time comparison of ExtraTrees achieved F1 0.5199, ROC-AUC 0.6832, and FAR 0.0733 at threshold 0.60, versus always-alarm F1 0.3845. The final time block was inspected during model comparison, so independent confirmation is still required.
- The available source has no verified project IDs, spans only about 56.4 hours, and contains 27.8% nonnumeric CPU-velocity values. The separately reported 370,278-row dataset is not present for independent reproduction.
- Probability calibration and conformal coverage fell short of target on the earlier stale frame; on the corrected frame they improved materially (coverage 0.78, ECE 0.279→0.241) but the 0.90 coverage target is still not met.
- The system is a research prototype, not a hardened product; the API has no verified authentication.

These limitations are addressed as future work in Chapter 11 and are presented deliberately to demonstrate critical evaluation rather than to be concealed.
