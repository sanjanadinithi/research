# CPU Spike Predictor — Academic Report (Draft)

**Deliverable:** evidence-based project report written against the university marking rubric.
**Status:** Stage E draft. Chapters are written only from verified project artefacts and confirmed runs. Where an external claim still needs checking it is flagged `[VERIFY]` so no unverified citation is presented as fact.

## Graded scope
The graded product is **`cpu_spike_predictor`** only: a Random-Forest imminent-CPU-failure classifier plus a Decision Advisor, served through FastAPI and a live CSV reader. Component 2 (Queue-Aware CPU Spike Analyzer) and Component 3 (MUP memory predictor) are **external data sources**, described briefly, not graded deliverables.

## Honesty note (important)
An exploratory later-time comparison of ExtraTrees on the currently available raw Component-2 export, run with `src.temporal_holdout`, achieved F1 0.5199 and ROC-AUC 0.6832 at the fixed 0.60 threshold, above the always-alarm F1 baseline of 0.3845. FAR was 0.0733, but recall was 0.4337. The final time block was inspected during model comparison, so these are diagnostic figures, not an unbiased confirmatory result. The 27.8% invalid-velocity rate is an additional data limitation. The separately reported 370,278-row, 37-hour dataset is not present in the workspace, so its metrics have not been independently reproduced. The previously circulated **F1 = 0.9513 is not reproducible** and remains withdrawn.

## Chapter → rubric map

| Chapter | File | Rubric criterion (→ overall) |
|---|---|---|
| Abstract | `01_abstract.md` | D Idea delivery |
| 1. Introduction & Background | `02_introduction.md` | A Research (10%) |
| 2. Problem, Aim, Objectives, Scope | `03_problem_and_scope.md` | A Problem/gap (→5%) |
| 3. Literature Review | `04_literature_review.md` | A Literature (→5%) |
| 4. Requirements (FR/NFR) | `05_requirements.md` | C (→15.75%) |
| 5. System Architecture & Design | `06_architecture.md` | C System design (→11.25%) |
| 6. Technology Selection | `07_technology.md` | C Tools/tech (→15.75%) |
| 7. Implementation & Specialist Knowledge | `08_implementation.md` | B Specialist (10%) |
| 8. Testing & Evaluation | `09_testing_evaluation.md` | C (functional evidence) |
| 9. Security, Ethics & Limitations | `10_security_ethics.md` | C (→2.25%) |
| 10. Commercialization | `11_commercialization.md` | E (15%) |
| 11. Discussion, Conclusion, Future Work | `12_conclusion.md` | D |
| References (IEEE) | `99_references.md` | D IEEE (→4%) |
| Appendix A: reproducible evidence | `100_appendix_evidence.md` | C |

## Verified classifier result (chronological holdout — 2026-10-24)
- Source: `c2/Queue-Aware CPU Spike Analyzer/research_framework/final_research_dataset.csv`, 468,438 rows, 23 services, about 56.4 hours.
- Labeled frame: 464,239 rows after excluding incomplete five-minute target windows.
- Final test block: 92,848 rows; positive rate 0.2380.
- ExtraTrees, fixed threshold 0.60: precision 0.6490 · recall 0.4337 · F1 0.5199 · FAR 0.0733 · ROC-AUC 0.6832 · PR-AUC 0.5707.
- Always-alarm test F1: 0.3845.
- Validation-selected threshold 0.71: precision 0.7428 · recall 0.4010 · F1 0.5208 · FAR 0.0434. Threshold selection used validation, but final-block reuse during model comparison means it is not confirmatory.
- Source CPU-velocity invalid rate: 27.8%; 130,322 missing values recovered from prior samples, 17 required neutral fallback.
- User-reported 370,278-row / 37-hour frame: not available in workspace; reported metrics not independently reproduced.
- Focused tests: `pytest tests\test_pipeline.py -q` → 12 passed.
- Other Advisor, calibration, TTF and simulation results are separate artifacts and are not combined with this classifier run.
