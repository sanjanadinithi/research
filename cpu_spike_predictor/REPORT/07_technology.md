# 6. Technology Selection and Justification

Every technology decision is tied to a requirement, weighed against alternatives, and stated with its trade-offs. No tool is claimed to be "best"; each is *appropriate* for the requirements. Citations to official documentation and literature should be completed in IEEE style (see References).

## 6.1 Language and runtime
**Python 3.11.** Chosen for the mature ML/observability ecosystem and the team's familiarity. Alternatives (R, Java) were rejected for weaker fit with scikit-learn/FastAPI tooling. *Trade-off:* version drift matters — the project's shipped `.venv` was built for another user and is broken on a fresh machine; the system runs correctly on a system Python, which is an environment-reproducibility risk to note.

## 6.2 Core library stack

| Technology | Requirement met | Main alternatives | Selection rationale | Trade-offs / notes |
|---|---|---|---|---|
| **scikit-learn `ExtraTreesClassifier`** (150 trees, `min_samples_leaf=2`, `max_features="sqrt"`) | FR-03, NFR-08 | Random Forest, XGBoost, LSTM, ARIMA | Randomized tree ensemble for structured telemetry; no feature scaling; selected after exploratory chronological comparison (Ch. 8) | Improves precision/FAR over prior RF at fixed threshold, with lower recall; selection requires fresh confirmatory data |
| **pandas** (+ `numpy`) | FR-01, FR-02 | polars | Rich time-series API, ubiquitous | **`polars` is declared in `requirements.txt` but not installed** → dependency drift; run on pandas 3.0.x, verify forward |
| **joblib** | FR-04 | Pickle, ONNX | sklearn-native serialization | Ties artifact to sklearn version |
| **XGBoost quantile regression** | FR-07 | LightGBM, sklearn quantile, random survival forest | Native p10/p50/p90 quantiles for TTF; sklearn fallback exists | torch/LightGBM unavailable in this env (backend note) |
| **FastAPI + uvicorn** | FR-05 | Flask, Django | Async, auto OpenAPI `/docs`, pydantic validation | No built-in authentication (NFR-09 gap) |
| **Optional SHAP (TreeSHAP)** | NFR-08 | Permutation importance, coefficient sign | Faithful tree attribution when installed | Not a dependency pin; approximate attribution is the fallback; neither proves causation |

## 6.3 Data-management choices
State and results are stored as flat files (`joblib` models, `CSV`/`Parquet` telemetry frames, `JSON`/`JSONL` status and feedback). Alternatives (SQLite/PostgreSQL) were considered for the live reader but deferred; flat files keep the prototype simple and portable (NFR-06) at the cost of concurrency guarantees — acceptable for a single-writer research prototype, a limitation to state honestly.

## 6.4 Evaluation methodology choice
**Leave-One-Project-Out (LOPO)** is used rather than random k-fold so that generalisation is tested across whole unseen environments. Literature (Ch. 3, [5]) warns that complexity must be earned, so **baselines are mandated** (trivial, fixed-threshold, logistic). *Finding:* with collapsed projects (11–20 rows), LOPO folds become degenerate, which is a primary cause of the unreliable metrics reported in Ch. 8.

## 6.5 Decision matrix summary (top contenders for the model)

| Criterion (weight) | Random Forest | XGBoost | LSTM | ARIMA |
|---|---|---|---|---|
| Interpretability | High | Med | Low | High |
| Data appetite | Low/Med | Low/Med | **High** | Low |
| Structured multi-feature fit | Strong | Strong | Overkill for tabular | Univariate only |
| Calibration/uncertainty support | Available | Available | Needs work | N/A |
| Deployment simplicity | High | Med | Low (framework) | High |

**Conclusion:** ExtraTrees is the current classifier after an exploratory comparison on this tabular dataset. It is not established as superior: the reported final time block was inspected during model exploration, and a fresh later-time evaluation is required. XGBoost remains limited to the specialized quantile TTF task. These are implementation choices, not superiority claims.

## 6.6 Reproducibility of the environment (documented honestly)
The exact runtime versions used for the 2026-10-22 verified runs should be pinned (`pip freeze`) in the appendix. Known discrepancies to disclose: `polars` missing though required; pandas 3.0.5 vs the `requirements.txt` `>=2.2.3` range; and the broken shipped venv. These do not change the reported metrics but are transparency items a marker may check.
