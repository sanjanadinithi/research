# Appendix A — Reproducible Evidence

All quantitative claims in this report can be regenerated from the repository. This appendix records the exact provenance so a marker (or supervisor) can verify them.

## A.1 Environment (verified 2026-10-24)
- Interpreter used for the runs: **system Python 3.11.9** (the repository's shipped `.venv` is broken on this machine — it references another user's base interpreter; this is an environment-reproducibility issue to disclose).
- Package versions observed: `pandas 3.0.5`, `scikit-learn 1.9.0`, `numpy 1.26.4`, `joblib 1.5.3`, `matplotlib 3.8.3`, `seaborn 0.13.2`, `xgboost 3.2.0`, `shap 0.51.0`, FastAPI/uvicorn present.
- **Discrepancy to disclose:** `polars` is declared in `requirements.txt` but not installed; `requirements.txt` pins `pandas>=2.2.3` while the run used pandas 3.0.5. Pin a `pip freeze` before submission.

## A.2 Commands executed
```powershell
# from cpu_spike_predictor/
python -m src.temporal_holdout --cpu-data ..\c2\Queue-Aware CPU Spike Analyzer\research_framework\final_research_dataset.csv --output-dir outputs
python -m pytest tests\test_pipeline.py -q
```
The temporal evaluation writes `outputs/temporal_holdout_metrics.json` and
`outputs/temporal_holdout_predictions.csv`. The focused pipeline suite returned
12 passed. On 2026-10-24 the aligned frame was rebuilt and the Advisor/calibration
and LOPO analyses were additionally rerun on the corrected frame:

```powershell
python _refit.py                 # rebuild aligned frame from current Comp2 schema (464,239 rows)
python _tune.py                  # LOPO + per-project threshold tuning on out-of-fold probabilities
python -m src.advisor.evaluate   # Advisor / calibration on the corrected frame
python -m pytest tests/ --ignore=tests/test_live_inference.py -q   # 79 passed
```

## A.3 Data provenance
- Raw source: `c2/Queue-Aware CPU Spike Analyzer/research_framework/final_research_dataset.csv` (468,438 rows, 23 services, approximately 56.4 hours, six cloud-provider values, no true project ID).
- Labeled source frame: 464,239 rows after removing 4,199 rows without a complete five-minute future window.
- The separate 370,278-row / 37-hour frame described in an external result summary is not present in the workspace.

## A.4 Headline numbers → source artifact
| Number | Value | Source |
|---|---|---|
| ExtraTrees fixed-threshold precision / recall / F1 / FAR | 0.6490 / 0.4337 / 0.5199 / 0.0733 | `outputs/temporal_holdout_metrics.json` |
| ExtraTrees fixed-threshold ROC-AUC / PR-AUC | 0.6832 / 0.5707 | same |
| Always-alarm F1 | 0.3845 | same |
| Validation-selected threshold / test F1 / FAR | 0.71 / 0.5208 / 0.0434 | same; recall 0.4010 |
| Invalid CPU-velocity rate and recovery | 27.8%; 130,322 recovered, 17 neutral fallback | loader log and raw source audit |

**Evaluation caveat:** model comparisons included the final time block, so these
values are exploratory and not an independent confirmatory estimate. Obtain
newer time-ordered observations after freezing model and threshold before
claiming validated performance.

## A.5 Artifacts to supersede (do not cite as results)
- `outputs/lopo_results.csv` (per-project F1 0.93–0.97): stale, produced from an older Component-2 export; **not reproducible** on current data. Label it historical/invalid.
- `outputs/advisor_evaluation_summary.json` and related Advisor reports were **rerun on the corrected 464k frame on 2026-10-24** (see A.7). The pre-fix version (FAR 0.997, ECE 0.57, 1 fold) was measured on the stale frame and is superseded.
- Any reference to **F1 = 0.9513** as a current result: withdrawn (Ch. 8).

## A.6 Figures/diagrams to insert before submission
1. System architecture + data-flow (from Ch. 5 / regenerate from `src/` imports).
2. Sequence diagram for `POST /api/advisor/decide`.
3. PR curve with the majority-baseline reference line (`_auc.py` probabilities).
4. Per-fold metric table replacing pooled-only reporting once the data is repaired.
5. UI/`/docs` screenshots only if actually captured; never fabricated.

## A.7 Corrected-frame LOPO, threshold tuning, and a data-integrity bug (verified 2026-10-24)

**Bug found and fixed (silent stale-parquet serving).** `save_aligned_telemetry` wrote
the correct 237 MB CSV but `to_parquet` raised `ArrowTypeError: Expected bytes, got a
'float' object` on the mixed-type `cpu_mean` column. The old `except` only logged a
warning, so the 2-year-old 71,355-row parquet persisted; because `load_aligned_telemetry`
*prefers* parquet, `advisor.evaluate` and the serving path were silently scoring the
broken frame. Fix: new `_prepare_parquet_safe` coerces object columns that are ≥90%
numeric (strays→NaN) and casts the rest to string, and the write now **raises** on
failure instead of skipping. The parquet was regenerated (464,239 rows); every
downstream reader now uses the corrected frame.

**LOPO (ExtraTrees, rebuilt frame, fixed 0.60 threshold).** Pooled out-of-fold
ROC-AUC 0.6675, PR-AUC 0.3643, prevalence 0.2511 (real, above-chance ranking —
versus ROC-AUC 0.148 / below-chance on the stale frame). Per-cluster F1/ROC-AUC at
0.60: azure 0.351/0.634, oracle 0.274/0.626, railway 0.434/0.848, render 0.104/0.944,
other 0.937/0.998, unknown 1.000/1.000.

**Per-project threshold tuning** (maximise F1 subject to FAR ≤ 0.15 on out-of-fold
probabilities) — the fixed 0.60 was the main remaining weakness, not the ranking:

| Cluster | Threshold | Precision | Recall | F1 | FAR |
|---|---:|---:|---:|---:|---:|
| azure | 0.86 | 0.360 | 0.367 | 0.364 | 0.150 |
| oracle | 0.16 | 0.917 | 0.530 | 0.671 | 0.091 |
| railway | 0.47 | 0.490 | 0.515 | 0.502 | 0.149 |
| render | 0.59 | 0.881 | 0.863 | 0.872 | 0.061 |

Tuning lifted the four real-cloud **macro F1 from 0.291 → 0.602** (render 0.104→0.872)
and pooled micro F1 to 0.540 (FAR 0.135). `other`/`unknown` (243/38 rows) are near-perfect
small-sample artifacts and are excluded from the real-cloud macro. **Caveat:** thresholds
were selected on the same out-of-fold predictions they are reported on (optimistic); a
held-out calibration split is required before treating these as confirmatory.

**Advisor on the corrected frame** (`advisor_evaluation_summary.json`): baseline F1 0.314 /
FAR 0.222; forecaster F1 0.469, precision 0.677, FAR 0.057, TTF MAE 12.18 min; calibration
ECE 0.279→0.241, Brier 0.220→0.207, conformal coverage 0.782, 6/6 folds. Honest regression
to disclose: `decision_accuracy_advisor` 0.174 is *below* baseline 0.279 (unnecessary-restart
rate 0.273) — the cost-sensitive action-selection layer, not the alarm detector, is the
remaining weak spot.
