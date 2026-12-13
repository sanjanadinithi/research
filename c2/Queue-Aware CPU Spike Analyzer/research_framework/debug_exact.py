import os
import sys

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import (confusion_matrix, precision_recall_curve,
                             precision_recall_fscore_support)
from sklearn.model_selection import TimeSeriesSplit

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATASET_PATH = os.path.join(SCRIPT_DIR, "final_research_dataset.csv")
sys.path.insert(0, SCRIPT_DIR)

from queue_analyzer import label_pre_failure


def _proba1(classifier, features):
    probabilities = classifier.predict_proba(features)
    if probabilities.shape[1] == 1:
        return np.ones(len(features)) if classifier.classes_[0] == 1 else np.zeros(len(features))
    return probabilities[:, list(classifier.classes_).index(1)]


def _make_classifier():
    return RandomForestClassifier(
        n_estimators=200,
        random_state=42,
        class_weight="balanced",
        min_samples_leaf=1,
        n_jobs=-1,
    )


def _chronological_split(data, train_fraction=0.7):
    # Bucket timestamps to whole seconds so rows from one polling second stay together.
    data = data.copy()
    data["_time_bucket"] = np.floor(data["timestamp"].astype(float))
    buckets = np.sort(data["_time_bucket"].unique())
    if len(buckets) < 2:
        return None, None, None
    split_bucket = buckets[max(1, min(len(buckets) - 1, int(len(buckets) * train_fraction)))]
    train = data[data["_time_bucket"] < split_bucket].copy()
    test = data[data["_time_bucket"] >= split_bucket].copy()
    return train, test, split_bucket


def _select_threshold(train, features):
    buckets = np.sort(train["_time_bucket"].unique())
    if len(buckets) < 4:
        return 0.5, None

    oof_probabilities = []
    oof_targets = []
    for train_idx, validation_idx in TimeSeriesSplit(n_splits=3).split(buckets):
        train_buckets = buckets[train_idx]
        validation_buckets = buckets[validation_idx]
        fold_train = train[train["_time_bucket"].isin(train_buckets)]
        fold_validation = train[train["_time_bucket"].isin(validation_buckets)]
        if fold_train["target"].nunique() < 2 or fold_validation.empty:
            continue
        classifier = _make_classifier()
        classifier.fit(fold_train[features], fold_train["target"])
        oof_probabilities.extend(_proba1(classifier, fold_validation[features]))
        oof_targets.extend(fold_validation["target"].to_numpy())

    if len(oof_targets) < 10 or len(np.unique(oof_targets)) < 2:
        return 0.5, None

    precision, recall, thresholds = precision_recall_curve(oof_targets, oof_probabilities)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-9)
    candidates = [(float(threshold), float(score))
                  for threshold, score in zip(thresholds, f1[:len(thresholds)])]
    if not candidates:
        return 0.5, None
    threshold, best_f1 = max(candidates, key=lambda item: (item[1], -item[0]))
    return threshold, best_f1


def main():
    if not os.path.exists(DATASET_PATH):
        print(f"Dataset not found: {DATASET_PATH}")
        return 1

    df = pd.read_csv(DATASET_PATH, on_bad_lines="skip", low_memory=False)
    required = {"service", "timestamp", "actual_failure", "cpu_percent", "qpi"}
    missing = sorted(required - set(df.columns))
    if missing:
        print(f"Dataset is missing required columns: {', '.join(missing)}")
        return 1

    df["timestamp"] = pd.to_numeric(df["timestamp"], errors="coerce")
    df["actual_failure"] = pd.to_numeric(df["actual_failure"], errors="coerce")
    df = df.dropna(subset=["timestamp", "actual_failure"]).sort_values(
        ["service", "timestamp"]
    ).reset_index(drop=True)

    # Derive the 30-second early-warning target in memory; leave the source CSV untouched.
    df = label_pre_failure(df, lookahead_sec=30)
    labeled = df[df["ml_label"].isin([0, 1])].copy()
    print(f"Dataset: {DATASET_PATH}")
    print(f"All labeled target counts before quality filters: {labeled['ml_label'].value_counts().to_dict()}")

    eligible = labeled.copy()
    if "baseline_tier" in eligible:
        before = len(eligible)
        eligible = eligible[eligible["baseline_tier"] != "CALIBRATING"]
        print(f"Excluded calibration rows: {before - len(eligible)}")
    if "cpu_metric_suspect" in eligible:
        before = len(eligible)
        eligible = eligible[pd.to_numeric(eligible["cpu_metric_suspect"], errors="coerce") == 0]
        print(f"Excluded CPU-suspect rows: {before - len(eligible)}")
    if "queue_stale" in eligible:
        before = len(eligible)
        eligible = eligible[pd.to_numeric(eligible["queue_stale"], errors="coerce") == 0]
        print(f"Excluded stale-queue rows: {before - len(eligible)}")

    if eligible.empty:
        print("No labeled rows remain after calibration and telemetry-quality filters.")
        return 0

    eligible["target"] = eligible["ml_label"].astype(int)
    print(f"Rows with usable CPU and queue telemetry: {len(eligible)}")
    print(f"Target counts (0=normal, 1=pre-failure): {eligible['target'].value_counts().to_dict()}")

    train, test, split_bucket = _chronological_split(eligible)
    if train is None:
        print("Not evaluable: fewer than two distinct timestamp buckets.")
        return 0
    print(f"Chronological split at Unix-second bucket {int(split_bucket)}")
    print(f"Train target counts: {train['target'].value_counts().to_dict()}")
    print(f"Test target counts: {test['target'].value_counts().to_dict()}")

    if train["target"].nunique() < 2 or test["target"].nunique() < 2:
        print("NOT EVALUABLE: the chronological holdout must contain both target classes.")
        print("Collect additional failures in a later time period; no random split is used because it leaks time-series information.")
        return 0

    feature_sets = {
        "Model A (CPU only)": ["cpu_percent"],
        "Model D (CPU + QPI)": ["cpu_percent", "qpi"],
    }
    target = "target"
    for name, features in feature_sets.items():
        train_x = train[features].replace([np.inf, -np.inf], np.nan).fillna(0)
        test_x = test[features].replace([np.inf, -np.inf], np.nan).fillna(0)
        threshold, oof_f1 = _select_threshold(train.assign(target=train[target]), features)
        classifier = _make_classifier()
        classifier.fit(train_x, train[target])
        probabilities = _proba1(classifier, test_x)
        predictions = (probabilities >= threshold).astype(int)
        precision, recall, f1, _ = precision_recall_fscore_support(
            test[target], predictions, average="binary", zero_division=0
        )
        matrix = confusion_matrix(test[target], predictions, labels=[0, 1])
        false_positives = int(matrix[0, 1])
        false_negatives = int(matrix[1, 0])

        print(f"\n{name}: features={features}")
        print(f"Threshold={threshold:.4f}; OOF F1={oof_f1 if oof_f1 is not None else 'unavailable'}")
        print(f"Precision={precision:.3f}, Recall={recall:.3f}, F1={f1:.3f}")
        print(f"False positives={false_positives}, false negatives={false_negatives}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())