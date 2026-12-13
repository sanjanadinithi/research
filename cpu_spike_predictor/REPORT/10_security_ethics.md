# 9. Security, Ethics and Operational Considerations

*(Category C sub-criterion, 5% of implementation.)* These considerations are analysed against the *actual* prototype, distinguishing implemented controls from those that are required but absent. No compliance claim (e.g. GDPR) is made without evidence of applicability.

## 9.1 Privacy of collected telemetry
The classifier inputs are aggregate resource metrics (CPU percentage, queue length, arrival/processing rates). The design does **not** ingest process names, command lines, or per-user data as model features, which materially limits privacy exposure. Host/service identifiers and any log content originating upstream (Component 2) are, however, persisted in the telemetry files and outputs. **Risk:** stored `service`/`instance_id` fields could reveal infrastructure topology. **Mitigation:** retain only necessary identifiers, mask or hash instance IDs at rest, and define a retention window for `outputs/*.jsonl` and the aligned frame.

## 9.2 Least privilege of the monitoring agent
The predictor reads CSV files over the local filesystem and serves an API; it does not require elevated privileges, and it never connects to a cluster. This is consistent with least-privilege: the monitoring/scoring function is separable from any remediation function (which is not implemented). **Recommendation:** if a real executor is ever added, it must run under a narrowly-scoped, audited service account, not the predictor's own identity.

## 9.3 Authentication and access control (current gap)
The FastAPI service exposes `/predict`, `/batch_predict` and `/api/advisor/*` with **no verified authentication or authorisation** (NFR-09, not met). For a local prototype this is tolerable; for any shared or production deployment it is a **blocking** security requirement. **Required controls:** bearer/API-key or mTLS authentication, role-based authorisation for advisory endpoints, rate limiting, and input validation beyond pydantic schema checks.

## 9.4 Protection of stored metrics and credentials
Artifacts (models, telemetry frames, JSONL logs) are stored on disk unencrypted. **Risk:** leakage of operational topology if the workspace is exposed. **Mitigation:** encryption at rest for any production store, filesystem permission hardening, and explicit secret management (no credentials in code/config).

## 9.5 Model drift and prediction reliability
Drift detection is implemented as an *advisory*: it can recommend keeping, adjusting a threshold, or retraining, and suggestions are logged rather than silently applied. This is an ethical safety property — the model does not unilaterally change its own operating point. The flip side, evidenced in Chapter 8, is that **uncalibrated** probabilities (coverage 0.42 vs 0.90) should not be presented to operators as trustworthy real-world likelihoods.

## 9.6 False positives, missed spikes and alert fatigue
At the fixed 0.60 threshold, the latest chronological test had FAR 0.208, which may still create material **alert fatigue** for operators. A threshold selected on validation reduced test FAR to 0.062, but also reduced recall to 0.386 and F1 below the fixed-threshold result. Ethically, neither operating point should be deployed without an agreed alert-cost target and prospective validation. **Mitigation before use:** define acceptable false alarms and minimum recall with operators, use the gray-zone review flag to route borderline cases to humans, and measure alerts-per-hour as an acceptance test.

## 9.7 Automated remediation risk
The system deliberately stops at *recommendation*; mitigation commands are generated but never executed, and higher-tier actions are flagged for operator approval. This human-in-the-loop boundary is the correct ethical posture for a prototype: automated restarts/scaling driven by an unvalidated model could cause outages. Any future automation must add approvals, guardrails, rollback tests and monitoring.

## 9.8 Transparency, interpretability and human oversight
Explanations are produced via attribution (approximate, or TreeSHAP when available). These describe *model behaviour*, not proven causation, and are worded accordingly. A short plain-language brief supports human oversight rather than replacing it.

## 9.9 Summary posture
The prototype's security/ethics design is **appropriate for a local research system** (read-only, least-privilege, human-in-the-loop) but **not production-ready**: authentication, secrets handling, retention policy, and a validated false-alarm operating point are required before any real deployment.
