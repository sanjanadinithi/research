# 5. System Architecture and Design

## 5.1 Design overview
The system is organised as a pipeline with a clean separation between an **offline** workflow (learn and evaluate from historical data whose outcomes are known) and an **online** workflow (score new telemetry whose outcomes are not yet known). A distinct **decision-support layer** (the Decision Advisor) sits on top of the base classifier. Component-2 CPU/queue data and Component-3 memory data enter through an ingestion boundary; predictions leave through a REST API or a live CSV reader.

## 5.2 Architecture diagram
```mermaid
flowchart TD
    C2["Component 2: CPU + queue telemetry"] --> ING["Ingestion & schema validation"]
    C3["Component 3: memory risk signal"] --> ING
    ING --> LABEL["Derive target: imminent_failure"]
    LABEL --> CV["Offline: LOPO cross-validation"]
    CV --> EVAL["Metrics, baselines, prediction files"]
    LABEL --> TRAIN["Train ExtraTrees (CPU/queue only)"]
    TRAIN --> RF["cpu_rf_model.joblib"]
    TRAIN --> TTF["Train TTF forecaster (XGBoost quantile)"]
    RF --> API["FastAPI /predict, /batch_predict"]
    RF --> LIVE["Live CSV reader (poller + checkpoint)"]
    TTF --> ADV["Decision Advisor"]
    API --> ADV
    C3 --> ADV
    ADV --> OUT["Risk, TTF, ranked actions, brief"]
    OUT --> LOG["JSON/JSONL status + feedback"]
```
*(Diagram is derived from the actual module graph; regenerate as the code evolves.)*

## 5.3 Components and responsibilities

| Component | Source module | Responsibility | Key dependency |
|---|---|---|---|
| Ingestion | `src/ingestion.py` | Load/validate Comp2 + Comp3; derive `ground_truth_failure` and `imminent_failure`; align frame | pandas |
| Model | `src/model.py` | Train/persist ExtraTrees on 10 Comp2 features | scikit-learn, joblib |
| Validation | `src/validation.py` | LOPO cross-validation; per-fold metrics; single-project 80/20 fallback | scikit-learn |
| MTTA | `src/mtta.py` | Mean-Time-To-Anticipate (lead-time) analysis | pandas |
| API | `src/api.py` | `/predict`, `/batch_predict`, `/api/advisor/*`, health/readiness/metrics | FastAPI |
| Live reader | `src/live_inference.py` | Poll upstream CSVs, score, checkpoint, write outputs | model artifact |
| Advisor | `src/advisor/*` | TTF, cost policy, calibration, prioritisation, drift, feedback, brief | XGBoost, optional SHAP |
| Mitigation | `src/mitigation.py` | **Generate** command strings + cooldown bookkeeping (not executed) | — |

## 5.4 Data flow for a single online request (`POST /predict`)
1. Client sends service name, the ten CPU/queue fields, and optional memory fields.
2. The service loads/uses the persisted tree-ensemble model and formats the feature vector.
3. The classifier returns a probability; the base policy compares it to the CPU alarm threshold (0.60).
4. A memory alarm may also be evaluated (memory probability ≥ 0.70, an affirmative alert, or a WARNING/FAILURE label).
5. The API returns an alarm level, a recommendation, an explanation (approximate attribution or TreeSHAP when available) and a generated runbook/mitigation string.
6. The outcome is unknown now; correctness can only be judged later, offline.

A notable design rule: if the API receives an all-zero CPU block (a memory-only update), it may reuse a *recently measured* CPU prediction for that service only if that measurement is no more than 30 seconds old, preventing a meaningless zero-baseline from overwriting fresh status.

## 5.5 Component interactions and boundaries
- **Leakage boundary (deliberate):** Component-3 memory predictions are *never* model inputs; they influence only downstream decision rules. This preserves an honest test of CPU/queue signals.
- **Training/inference boundary:** the online path uses only a saved model artifact; it never retrains per row.
- **Human-control boundary:** advisory actions and mitigation commands stop at recommendation; nothing is executed against infrastructure.

## 5.6 Failure handling
- Ingestion performs fail-fast schema validation.
- The live reader keeps a checkpoint of processed rows to resume without replay, with retry handling for partial writes (though a first-run checkpoint key bug is documented in Ch. 8).
- Drift monitoring can *recommend* retraining or threshold changes; recommendations are recorded, never silently applied.

## 5.7 Deployment view
Locally, the API binds to `127.0.0.1:8000` with an interactive `/docs` page. The live reader runs as a separate polling process (CLI default interval 5 s). There is currently **no production deployment** and **no authentication layer** — both are future-work items (Ch. 9).
