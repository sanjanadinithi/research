# 3. Literature Review

This chapter organises prior work into themes rather than listing paper summaries, then synthesises what the field implies for this project. All sources are real and locatable; fields marked `[VERIFY]` must be confirmed against the publisher page (author list, venue, pages, DOI) before submission, in line with IEEE practice. No result or metric has been invented.

## 3.1 Theme — Forecasting a value vs predicting an event
Two distinct tasks recur in the literature. The first **forecasts a future resource-usage value**: Taheri et al. use machine learning to predict resource usage of microservice chains [1] `[VERIFY]`, and Shaikh et al. apply regression trees/gradient boosting to cloud VM CPU workload [2] `[VERIFY]`. The second **predicts a discrete failure or anomaly**: Asmawi et al. predict cloud job/task failure from Google cluster traces using both traditional ML and deep learning [3] `[VERIFY]`, while Moens et al. target context-aware anomaly detection for AIOps [4] `[VERIFY]`.

**Implication.** CPU Spike Predictor belongs to the *event-prediction* camp: its target is binary `imminent_failure`, not a CPU percentage. This directly justifies the choice of classification metrics (precision, recall, false-alarm rate) over error metrics such as MAE, which are used only for the separate time-to-failure component.

## 3.2 Theme — Is a complex model necessary?
A recurring caution is that sophisticated models do not always beat simpler ones. Christofidi et al. ask explicitly whether machine learning is *necessary* for cloud resource-usage prediction and find that patterns differ across resource types and usage levels, with simpler approaches often competitive [5]. In the general time-series domain, Siami-Namini et al. compare ARIMA with LSTM and find LSTMs can outperform ARIMA but require substantially more training data [6].

**Implication.** Two consequences follow. First, selecting a Random Forest — a strong, interpretable, low-data tree ensemble — over a sequence model (LSTM) is defensible for a student-scale dataset. Second, the project must justify the model **against realistic baselines**, not assume superiority. This motivated the baseline study in Chapter 8, where a logistic learner and fixed-threshold rules are compared to the Random Forest.

## 3.3 Theme — Uncertainty, calibration and conformal prediction
Predicted probabilities are only useful if they are *calibrated* — a 70% prediction should occur about 70% of the time. Conformal prediction provides distribution-free coverage guarantees under an exchangeability assumption, as described in Tibshirani's tutorial treatment [7]. When exchangeability is violated (for example, by distribution shift or heavy class imbalance), coverage can fall well short of its nominal target.

**Implication.** The project's calibration and conformal module is built on this idea. The honest finding — conformal coverage of 0.42 against a 0.90 target and no reduction in Expected Calibration Error — is a direct, textbook-consistent consequence of the imbalanced, non-exchangeable evaluation frame. This is reported as a limitation, not concealed.

## 3.4 Theme — Data sources and reproducibility
Cluster workload traces are the standard empirical substrate. Google published a 29-day Borg cluster trace and later a 2019 trace [8]; Bappy et al. provide a detailed characterisation of the 2019 workload traces [9].

**Implication.** Where the project's own Component-2 export is defective (Chapter 8), such public datasets are the recommended route to an honest external validation, and are named as future work.

## 3.5 Theme — Operational reality: lead time and alert fatigue
Monitoring platforms have commoditised prediction. Grafana Cloud offers native machine-learning **forecasting and anomaly detection** [10]; Datadog's Watchdog provides automatic anomaly, outlier and **forecast** monitoring [11]; Kubernetes Horizontal Pod Autoscaling is largely **reactive** [12], a limitation recent research such as InferScale addresses with predictive autoscaling [13] `[VERIFY]`. Industry discussion of AIOps repeatedly identifies **alert fatigue** from false positives as a central operational problem [14] `[VERIFY]`.

**Implication.** Two conclusions shape the report's honesty. First, a "competitors cannot predict" claim would be **false**, so the value proposition in Chapter 10 must be narrower. Second, a near-1.0 false-alarm rate is not merely a metric — it maps directly to alert fatigue, the real-world failure mode the literature warns against. Reporting it prominently is therefore an act of engineering realism.

## 3.6 Synthesis and the space this project occupies
Across the themes, the field offers (i) mature value-forecasting, (ii) growing event/anomaly prediction, (iii) a caution that complexity must be earned, (iv) calibration as a first-class requirement, and (v) commoditised prediction in industry. The relatively under-served space — and this project's position — is a **lightweight, per-service, queue-aware, explainable early-warning classifier for small or self-managed deployments**, evaluated with disciplined baselines and honest uncertainty. Whether the current prototype *achieves* useful prediction is a separate, empirically answered question, addressed in Chapter 8.
