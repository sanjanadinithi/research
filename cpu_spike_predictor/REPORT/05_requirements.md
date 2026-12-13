# 4. Requirements Specification

This chapter lists functional requirements (what the system must do) and non-functional requirements (how well it must do them). Each functional requirement is classified **Implemented**, **Partial (module only)** or **Proposed** so the report never describes un-built capability as finished. Acceptance criteria state how a requirement is verified.

## 4.1 Functional requirements

| ID | Requirement | Priority | Status | Acceptance criterion |
|---|---|---|---|---|
| FR-01 | Ingest Component-2 CPU/queue telemetry and Component-3 memory predictions, validating schema | High | Implemented (`src/ingestion.py`) | Loading a file that lacks required columns raises a clear error |
| FR-02 | Derive ground-truth failure and a forward-window `imminent_failure` target per project | High | Implemented (`add_lead_time_labels`) | Row *i* positive iff failure occurs in *i … i+w* within the same project |
| FR-03 | Train a classifier using only the ten Component-2 features (memory excluded) | High | Implemented (`src/model.py`) | Feature matrix contains no Component-3 columns |
| FR-04 | Persist and reload the trained model artifact | High | Implemented (`joblib`) | `load_model()` reproduces identical predictions |
| FR-05 | Score new telemetry through a REST API and return risk, alarm, recommendation and explanation | High | Implemented (`src/api.py`) | `POST /predict` returns the documented schema |
| FR-06 | Provide a checkpointed live CSV reader for batch/on-file telemetry | Medium | **Partial** — implemented but a first-run checkpoint bug fails a test | See Ch. 8, test `test_live_inference.py` |
| FR-07 | Estimate time-to-failure with low/median/high bands | Medium | Implemented (`src/advisor/forecast.py`) | `decide` returns p10/p50/p90 |
| FR-08 | Rank candidate mitigation actions by expected cost | Medium | Implemented (`src/advisor/policy.py`) | Returns recommended action + ranked options |
| FR-09 | Produce a short plain-language operator brief | Medium | Implemented (`src/advisor/copilot.py`) | Brief reflects risk, action and top drivers |
| FR-10 | Flag borderline cases for human review | Medium | Implemented (gray-zone 0.45–0.65) | Review flag set inside the gray band |
| FR-11 | Group cascading alerts and prioritise the fleet | Low | **Partial — module only**, no REST fleet endpoint | Documented as limited/evaluated only |
| FR-12 | Detect drift and advise (keep / adjust threshold / retrain) | Low | Implemented (advisory only, suggestions never auto-applied) | Drift report produced; thresholds unchanged at runtime |
| FR-13 | Log operator feedback (accepted/ignored/overridden) | Low | Implemented (`src/advisor/feedback.py`) | Feedback appended to JSONL |
| FR-14 | Execute mitigation on a real cluster | — | **Explicitly out of scope** (commands generated, not run) | Not claimed as delivered |

## 4.2 Non-functional requirements

Targets clearly labelled **[UNVALIDATED]** are design intentions that the current data cannot yet confirm; they must not be presented as achieved results.

| ID | Category | Requirement | Status |
|---|---|---|---|
| NFR-01 | Accuracy | Meaningful discrimination above trivial baselines | **Partially met, exploratory** (ExtraTrees F1 0.5199 vs always-alarm 0.3845; ROC-AUC 0.6832); final time block was used in model selection — Ch. 8 |
| NFR-02 | False alarms | FAR low enough to avoid alert fatigue | **Improved but unvalidated** (FAR 0.0733 at threshold 0.60; 0.0434 at validation-selected 0.71, where recall is 0.4010); needs fresh later-time confirmation |
| NFR-03 | Lead time | Positive mean MTTA ahead of failure | **[UNVALIDATED]** on the latest chronological split; earlier MTTA figures use different artifacts |
| NFR-04 | Inference latency | Advisor-only p99 < 5 ms budget | Met on test machine (p99 0.573 ms) |
| NFR-05 | Full-inference latency | Bounded end-to-end response | **[UNVALIDATED]** — not yet measured |
| NFR-06 | Overhead | Lightweight, local, no vendor lock-in | Met by design (single model, CSV/pull API) |
| NFR-07 | Calibration | Predicted probability ≈ observed frequency | **Partially met** on the corrected 464k frame (conformal coverage 0.782 vs 0.90 target; ECE improved 0.279→0.241, Brier 0.220→0.207; 6/6 folds calibrated) — earlier "not met / coverage 0.42" was measured on the stale frame; see Appendix A.7 |
| NFR-08 | Interpretability | Explain principal drivers of a score | Met (approximate attribution / TreeSHAP when available) |
| NFR-09 | Security | Authenticated, authorised API callers | **Not met** — no verified authentication |
| NFR-10 | Maintainability | Modular code, tests, documentation | Met (module split; 79 passing tests) |
| NFR-11 | Reliability | Graceful handling of partial/duplicate input | Partial (checkpoint retry logic; first-run bug found). A silent stale-parquet failure was found and fixed — `save_aligned_telemetry` now coerces mixed-type columns and fails loudly if the parquet write fails (Appendix A.7) |

## 4.3 Requirement-to-evidence traceability
Every Implemented/Partial requirement maps to a source module and, where possible, to a test or regenerated artifact (see Appendix A). The requirements that are **not met** (NFR-01, NFR-02, NFR-07, NFR-09) are retained in the specification because they define the gap that future work must close — stating them is part of an honest engineering assessment, not a weakness.
