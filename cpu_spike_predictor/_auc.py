"""Throwaway: ROC-AUC / PR-AUC for RF (and logistic) out-of-fold predictions.
Non-destructive; reads data/processed/aligned_telemetry.csv only."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np, pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score, average_precision_score, roc_curve
from src.model import COMP2_CPU_FEATURE_COLS

df = pd.read_csv("data/processed/aligned_telemetry.csv")
df["project_id"] = df["project_id"].fillna("Proj_01")
TARGET = "imminent_failure"
X = df[COMP2_CPU_FEATURE_COLS].fillna(0).values
y = df[TARGET].values.astype(int)
prev = y.mean()

def oof(make_model):
    prob = np.zeros(len(df))
    for proj in df["project_id"].unique():
        m = df["project_id"].values != proj
        mdl = make_model().fit(X[m], y[m])
        prob[~m] = mdl.predict_proba(X[~m])[:, 1]
    return prob

rf = oof(lambda: RandomForestClassifier(n_estimators=100, class_weight="balanced", random_state=42, n_jobs=-1))
lr = oof(lambda: LogisticRegression(max_iter=1000, class_weight="balanced"))

def report(name, p):
    roc = roc_auc_score(y, p); ap = average_precision_score(y, p)
    print(f"{name:10s} ROC-AUC={roc:.4f}  PR-AUC={ap:.4f}  PR-lift={ap/prev:.3f}x (prevalence={prev:.4f})")

print(f"Rows={len(df)}  positives={int(y.sum())}  prevalence={prev:.4f}")
print(f"Trivial reference: ROC-AUC=0.500  PR-AUC={prev:.4f}\n")
report("RF", rf)
report("Logistic", lr)

# Best achievable FAR at matched recall, and FAR at high-threshold operating points
fpr, tpr, thr = roc_curve(y, rf)
for target_rec in (0.90, 0.80):
    i = int(np.argmax(tpr >= target_rec))
    print(f"RF at recall>={target_rec}: FPR(=FAR)={fpr[i]:.3f} thr={thr[min(i,len(thr)-1)]:.3f}")
