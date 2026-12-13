# 8. Testing and Empirical Evaluation

This chapter records the corrected evaluation of the CPU-failure classifier. The
results are deliberately reported with their data limitations; they are not a
deployment-performance claim.

## 8.0 Latest chronological holdout (2026-10-24)

This dated run is the latest result after fixing invalid CPU-velocity ingestion
and replacing the Random Forest with an ExtraTrees classifier.
It uses the raw workspace export
`c2/Queue-Aware CPU Spike Analyzer/research_framework/final_research_dataset.csv`,
which contains 468,438 rows, 23 services, and about 56.4 hours of timestamps.
It is **not** the 370,278-row, 37-hour dataset described in a separate result
summary; that exact dataset is not present in this workspace, so those reported
metrics could not be reproduced here.

The raw export has 130,339 nonnumeric `cpu_velocity` values (27.8%, rather than
the 35.2% reported for the other dataset). Ingestion now derives invalid
velocity values from the preceding CPU observation for the same service when
the elapsed time is valid. It recovered 130,322 values; 17 observations with no
usable preceding sample retained the neutral zero fallback. This calculation
uses past samples only.

For a later-time test, the data was ordered by timestamp and split into
chronological training, validation, and final test blocks. Five-minute gaps
were purged at split boundaries so the five-minute forward target did not cross
between blocks. The validation block selected a threshold by F1 from
0.05–1.00; the model was then refit on all pre-test data and evaluated once on
the untouched final block (92,848 rows; 23.8% positive). The always-alarm F1 on
that test block is 0.3845.

The previous zero-fill Random Forest is included as a same-split diagnostic
comparison. The latest ExtraTrees run uses 150 randomized trees, minimum leaf
size 2, square-root feature sampling, and unweighted class probabilities.

| Model and operating point | Threshold | Precision | Recall | F1 | FAR | ROC-AUC | PR-AUC |
|---|---:|---:|---:|---:|---:|---:|---:|
| Random Forest, before velocity repair | 0.60 | 0.4739 | 0.5739 | 0.5191 | 0.1991 | 0.6756 | 0.4706 |
| ExtraTrees, causal velocity recovery | 0.60 | 0.6490 | 0.4337 | 0.5199 | 0.0733 | 0.6832 | 0.5707 |
| ExtraTrees, validation-selected threshold | 0.71 | 0.7428 | 0.4010 | 0.5208 | 0.0434 | 0.6832 | 0.5707 |

At the unchanged 0.60 threshold, ExtraTrees reduced FAR from 0.1991 to 0.0733
and raised precision from 0.4739 to 0.6490, while recall fell from 0.5739 to
0.4337. F1 was nearly unchanged (0.5191 to 0.5199). Selecting 0.71 using the
validation block reduced FAR further to 0.0434 and produced F1 0.5208, with
recall 0.4010. Both F1 values exceed the always-alarm F1 of 0.3845; this is a
trade-off, not a universal improvement across all metrics.

**Important evaluation caveat:** the final 20% time block was already inspected
during exploratory model comparisons before selecting ExtraTrees. Therefore,
the numbers above are diagnostic and must not be described as a fresh,
unbiased confirmatory test. The validation-selected threshold itself uses only
the earlier validation block, but the algorithm choice has seen results from
the final time block. Confirm the chosen model on new later data before using
these scores as a thesis headline or operational claim. These results do not
validate the separate 370,278-row dataset, which is not available here. The
older LOPO run below is retained as a historical comparison and is not directly
comparable with this time split.

## 8.1 Historical LOPO audit (pre velocity-recovery)

The raw Component-2 export is
`c2/Queue-Aware CPU Spike Analyzer/research_framework/final_research_dataset.csv`.
It contains 468,438 rows and the empirical `actual_failure` signal, but uses
`qpi`, `service`, and `cloud_provider` rather than the canonical names previously
required by ingestion (`queue_pressure_index`, `service_name`, and `project_id`).
The older 71,355-row aligned frame had a 72.6% positive target rate and only three
substantial project groups; it is superseded and must not be used for current
classifier claims.

The corrected ingestion path now:

- Uses `actual_failure` as ground truth when present and rejects missing,
  non-binary labels instead of silently replacing them with zero.
- Uses `service` to keep each service's future-label window separate.
- Uses `cloud_provider` as a held-out cluster only when a true `project_id` is
  absent. These clusters are not asserted to be six distinct projects.
- Derives the canonical queue-pressure feature from queue depth, the supplied
  `qref`, incoming rate, and processing rate. The raw `qpi` is inconsistent with
  the documented [0, 1] range (it reaches 22), so it is not used as-is.
- Builds `imminent_failure` from failures occurring now or within the next five
  minutes of timestamped observations. It excludes 4,199 trailing rows without
  a complete future window.

The resulting evaluation frame has 464,239 rows, 23 services, and a 25.1%
positive rate (116,593 positive rows). This is substantially less inflated than
the old frame, but it is not a rare-event dataset.

## 8.2 Historical LOPO design

- **Split:** Leave-One-Cluster-Out. Each `cloud_provider` cluster is held out
  once; the Random Forest is retrained on all other clusters.
- **Features:** the ten CPU/queue features only; the failure label and other
  outcome fields are not model inputs.
- **Operating threshold:** fixed at 0.60, unchanged across folds.
- **Comparisons:** pooled and per-cluster metrics are compared with the
  always-alarm baseline. Threshold tuning on the held-out folds is not used.
- **Metrics:** precision, recall, F1, false-alarm rate (false-positive rate),
  ROC-AUC, and average precision (PR-AUC). PR-AUC is interpreted against the
  fold's positive prevalence.

The source export has six cloud-provider values, not six project IDs. The
`other` and `unknown` folds contain only 243 and 38 usable rows, respectively;
their scores are shown for completeness but are too small to support
generalization claims.

## 8.3 Historical LOPO results

### Pooled out-of-fold results

| Metric | Random Forest (threshold 0.60) | Always-alarm baseline |
|---|---:|---:|
| Positive prevalence | 0.2511 | 0.2511 |
| Precision | 0.4182 | 0.2511 |
| Recall | 0.6933 | 1.0000 |
| F1 | 0.5217 | 0.4015 |
| False-alarm rate | 0.3235 | 1.0000 |
| ROC-AUC | 0.7658 | 0.5000 |
| PR-AUC | 0.5042 | 0.2511 |

The classifier beats the trivial baseline on pooled F1 and ranking quality, but
its 32.3% false-alarm rate is still operationally high. It does not support a
claim of 96% F1 or production readiness.

### Per-cluster results

| Held-out cluster | Rows (positive) | Prevalence | Precision | Recall | F1 | FAR | ROC-AUC | PR-AUC | Always-alarm F1 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| azure | 334,557 (62,446) | 0.1867 | 0.2797 | 0.5800 | 0.3774 | 0.3429 | 0.6638 | 0.3282 | 0.3146 |
| oracle | 36,876 (24,118) | 0.6540 | 0.6167 | 0.7627 | 0.6820 | 0.8960 | 0.6304 | 0.8289 | 0.7908 |
| other | 243 (211) | 0.8683 | 1.0000 | 0.9147 | 0.9554 | 0.0000 | 0.9901 | 0.9984 | 0.9295 |
| railway | 16,197 (3,529) | 0.2179 | 0.4629 | 0.5446 | 0.5005 | 0.1760 | 0.8458 | 0.5875 | 0.3578 |
| render | 76,328 (26,256) | 0.3440 | 0.8141 | 0.9168 | 0.8624 | 0.1098 | 0.9447 | 0.8698 | 0.5119 |
| unknown | 38 (33) | 0.8684 | 1.0000 | 1.0000 | 1.0000 | 0.0000 | 1.0000 | 1.0000 | 0.9296 |

The perfect-looking `other` and `unknown` values are based on tiny test folds
(including only 32 and 5 negative examples) and are not reliable estimates.
Performance also varies substantially across the four larger clusters. Their
unweighted mean F1 is 0.6055, with mean FAR 0.3812.

## 8.4 Interpretation of the historical run

1. **The previous poor result came from a broken aligned frame, not proof that
   CPU telemetry has no predictive signal.** The raw source contains an
   empirical `actual_failure` column; ingestion previously did not recognize
   its name and did not preserve the source's real cluster identifiers.
2. **The corrected model shows some signal, not uniformly good generalization.**
   The earlier LOPO run showed substantial cluster variation and used a
   different model and evaluation protocol; do not combine its cluster scores
   with the chronological ExtraTrees results above.
3. **False alarms remain a serious problem.** Pooled FAR is 0.3235 and reaches
   0.8960 on `oracle`; threshold choice alone cannot make the model
   deployment-ready.
4. **Two folds are too small.** The export does not contain true project IDs;
   `cloud_provider` is only a proxy grouping. The small `other` and `unknown`
   groups should be expanded or excluded from any headline generalization claim.
5. **Queue-pressure provenance needs a further audit.** The corrected feature
   follows the documented QPI formula using the exported `qref`. Confirm that
   `qref` was calibrated without information from each held-out cluster before
   treating these scores as a final leakage-free estimate.
6. **The earlier F1 = 0.9513 and screenshot values are not reproduced by this
   corrected run and are not current claims.**

## 8.5 Historical verification notes

The focused pipeline tests pass (12 passed). They cover raw-schema aliases,
time-based per-service labels, incomplete target windows, fold metrics, and
fail-fast behavior for missing model inputs or targets, and causal velocity
recovery from invalid source values.

Before making a stronger accuracy claim:

1. Obtain stable project/tenant IDs instead of using cloud provider as a proxy.
2. Verify QPI calibration provenance and fit any learned preprocessing using
   training folds only.
3. Collect enough negative and positive examples in every held-out cluster.
4. Freeze the selected model and threshold, then evaluate on new untouched
   later-time data; report per-cluster sample counts and trivial baselines.

The defensible conclusion is that the corrected data pipeline produces a
reproducible, moderately predictive research result, but cross-cluster
performance and false-alarm burden remain inadequate for deployment claims.
