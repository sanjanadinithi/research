# 11. Discussion, Conclusion and Future Work

## 11.1 Discussion — what the project demonstrates and where it stops
The project delivers a coherent decision-support prototype: queue-aware ingestion, leakage-controlled features, an ExtraTrees failure classifier, a Decision Advisor with time-to-failure and cost-aware action ranking, and both REST and live-file inference paths. The focused pipeline suite covers causal recovery of invalid CPU-velocity values and the chosen classifier. These are engineering achievements and satisfy the design/implementation intent of the aim.

On the available raw Component-2 export, an exploratory chronological comparison of ExtraTrees achieved F1 0.5199, ROC-AUC 0.6832, and FAR 0.0733 at the fixed 0.60 threshold, versus always-alarm F1 0.3845. Precision improved over the earlier Random Forest while recall declined. The final time block was inspected during model comparison, so these values are diagnostic rather than an independent confirmatory test. The dataset covers only 23 services and about 56.4 hours, and 27.8% of raw CPU-velocity values were nonnumeric. The separate 370,278-row evaluation described in a user-provided summary is not available in the repository and has not been reproduced.

The report's conclusion is therefore measured: exploratory results suggest an above-baseline signal and a better precision/false-alarm trade-off, but neither operational usefulness nor transfer to other projects has been established. Fresh, untouched later-time data is needed to confirm model selection and performance.

## 11.2 Conclusions against the objectives
| Objective | Outcome |
|---|---|
| O1 proactive target | Achieved (forward-window label implemented) |
| O2 CPU/queue-only classifier | Achieved (leakage boundary enforced) |
| O3 generalisation vs baselines | Implemented; later-time classifier beats always-alarm F1 on available data, but cross-project generalisation remains unverified |
| O4 TTF + ranked advisory actions | Achieved as a decision-support layer (relative gains only) |
| O5 explainability + calibration | Explainability achieved; calibration **not validated** |
| O6 root-cause diagnosis | Achieved (schema, invalid-velocity and dataset-version limitations documented) |

## 11.3 Future work (prioritised, each testable)
1. **Reproduce the intended dataset** — provide and version the reported 370,278-row, 37-hour input so its label, feature-cleaning and evaluation claims can be rerun.
2. **Expand temporal and project coverage** — obtain stable project IDs and longer traces, then test with untouched later-time and held-out-project splits.
3. **External validation** — benchmark on public cluster traces (Google/Borg [8][9]) to test transfer beyond the lab environment.
4. **Fix the live-reader checkpoint bug** so FR-06 becomes fully Implemented.
5. **Calibration remediation** — retested on the corrected frame (coverage 0.78, ECE 0.241, Brier 0.207); close the remaining gap to the 0.90 coverage target and address the advisor action-selection regression (`decision_accuracy_advisor` 0.174 < baseline 0.279). A silent stale-parquet write failure was also found and fixed so downstream scoring no longer uses outdated data.
6. **Production hardening** — add authentication/authorisation, secrets and retention handling, and measure full end-to-end inference latency (NFR-05).
7. **Operator study** — a small supervised pilot to evaluate the Advisor brief and action ranking with real users, feeding the commercial roadmap in Chapter 10.

## 11.4 Closing statement
CPU Spike Predictor contributes a tested architecture for queue-aware, explainable, human-in-the-loop CPU-failure early warning and exploratory results that exceed a trivial baseline. Limited data coverage and reuse of the final time block during model selection prevent a confirmatory or deployment claim. The path to a validated — and potentially commercially useful — predictor depends on reproducing the intended dataset and confirming results across longer, independent service/project traces.
