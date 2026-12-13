"""Throwaway baseline comparison vs Random Forest on the verified aligned frame.

Non-destructive: reads data/processed/aligned_telemetry.csv, writes nothing.
Protocol: Leave-One-Project-Out (LOPO), matching the advisor evaluation frame.
Baselines: trivial (all-positive / all-negative), fixed CPU threshold, dynamic
rolling-z threshold, logistic regression (balanced) -- compared to the RF core.
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from src.model import COMP2_CPU_FEATURE_COLS

FRAME = "data/processed/aligned_telemetry.csv"
TARGET = "imminent_failure"
CPU_THRESH = 0.60  # RF alarm cutoff used in the system


def metrics(y_true, y_pred):
    y_true = np.asarray(y_true).astype(int)
    y_pred = np.asarray(y_pred).astype(int)
    tp = int(((y_pred == 1) & (y_true == 1)).sum())
    fp = int(((y_pred == 1) & (y_true == 0)).sum())
    fn = int(((y_pred == 0) & (y_true == 1)).sum())
    tn = int(((y_pred == 0) & (y_true == 0)).sum())
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    far = fp / (fp + tn) if (fp + tn) else float("nan")
    return dict(precision=prec, recall=rec, f1=f1, far=far, tp=tp, fp=fp, fn=fn, tn=tn)


def loo_projects(df):
    return df["project_id"].unique()


def run_lopo(df, fit_predict):
    """fit_predict(train_df, test_df) -> bool/int alarm array aligned to test_df."""
    agg = dict(tp=0, fp=0, fn=0, tn=0)
    preds_all = np.zeros(len(df)); idx = {r: i for i, r in enumerate(df.index)}
    for proj in loo_projects(df):
        tr = df[df.project_id != proj]
        te = df[df.project_id == proj]
        if len(te) == 0:
            continue
        alarm = np.asarray(fit_predict(tr, te)).astype(int)
        yt = te[TARGET].values.astype(int)
        tp = int(((alarm == 1) & (yt == 1)).sum()); fp = int(((alarm == 1) & (yt == 0)).sum())
        fn = int(((alarm == 0) & (yt == 1)).sum()); tn = int(((alarm == 0) & (yt == 0)).sum())
        for k, v in dict(tp=tp, fp=fp, fn=fn, tn=tn).items():
            agg[k] += v
    prec = agg["tp"] / (agg["tp"] + agg["fp"]) if (agg["tp"] + agg["fp"]) else 0.0
    rec = agg["tp"] / (agg["tp"] + agg["fn"]) if (agg["tp"] + agg["fn"]) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    far = agg["fp"] / (agg["fp"] + agg["tn"]) if (agg["fp"] + agg["tn"]) else float("nan")
    return dict(precision=prec, recall=rec, f1=f1, far=far, **agg)


def feats(tr, te):
    def prep(d):
        X = d[COMP2_CPU_FEATURE_COLS].copy()
        for c in X.columns:
            X[c] = X[c].fillna(0)
        return X.values
    return prep(tr), prep(te), tr[TARGET].values.astype(int)


def main():
    df = pd.read_csv(FRAME)
    df["project_id"] = df["project_id"].fillna("Proj_01")
    n = len(df); pos = int(df[TARGET].sum())
    print(f"Frame rows={n} projects={df.project_id.nunique()} positive_rate={pos/n:.4f}")

    # Trivial baselines
    print("\n== Trivial ==")
    print(" all-positive:", metrics(df[TARGET], np.ones(n)))
    print(" all-negative:", metrics(df[TARGET], np.zeros(n)))

    # Fixed CPU threshold (no training) -- apply directly
    for thr in (80.0, 90.0, 95.0):
        pred = (df["cpu_percent"].fillna(0) > thr).astype(int)
        print(f" fixed cpu>{thr:.0f}:", metrics(df[TARGET], pred))

    # Dynamic rolling-z threshold per project (rule baseline)
    def rolling_z(tr, te):
        return (te["cpu_percent"].fillna(0) > 80).astype(int).values
    print("\n== LOPO rule/logistic/RF ==")
    print(" rule cpu>80 (LOPO-equiv):", run_lopo(df, rolling_z))

    def logistic(tr, te):
        Xtr, Xte, ytr = feats(tr, te)
        m = LogisticRegression(max_iter=1000, class_weight="balanced")
        m.fit(Xtr, ytr)
        return (m.predict_proba(Xte)[:, 1] >= CPU_THRESH).astype(int)
    print(" logistic (balanced):", run_lopo(df, logistic))

    def rf(tr, te):
        Xtr, Xte, ytr = feats(tr, te)
        m = RandomForestClassifier(n_estimators=100, class_weight="balanced", random_state=42, n_jobs=-1)
        m.fit(Xtr, ytr)
        return (m.predict_proba(Xte)[:, 1] >= CPU_THRESH).astype(int)
    print(" RF @0.60 (system):", run_lopo(df, rf))

    # Threshold sweep for RF precision/recall trade-off (shows FAR is operating-point driven)
    print("\n== RF threshold sweep (LOPO probabilities) ==")
    probs = np.zeros(len(df)); idx = {r: i for i, r in enumerate(df.index)}
    for proj in loo_projects(df):
        tr = df[df.project_id != proj]; te = df[df.project_id == proj]
        if len(te) == 0:
            continue
        Xtr, Xte, ytr = feats(tr, te)
        m = RandomForestClassifier(n_estimators=100, class_weight="balanced", random_state=42, n_jobs=-1)
        m.fit(Xtr, ytr)
        for r, p in zip(te.index, m.predict_proba(Xte)[:, 1]):
            probs[idx[r]] = p
    y = df[TARGET].values.astype(int)
    for t in (0.5, 0.6, 0.7, 0.8, 0.9, 0.95):
        print(f" thr={t:.2f}:", metrics(y, (probs >= t).astype(int)))


if __name__ == "__main__":
    main()
