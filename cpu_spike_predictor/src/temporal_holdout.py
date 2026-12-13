"""Chronological train/validation/test evaluation for CPU failure prediction."""

import argparse
import json
import logging
import os

import numpy as np
import pandas as pd
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)

from src.ingestion import DEFAULT_COMP2_CSV, load_cpu_features
from src.model import (
    MODEL_FAMILY,
    get_features_and_target,
    predict_probabilities,
    train_model,
)

logger = logging.getLogger(__name__)


def _binary_metrics(y_true: pd.Series, probabilities: np.ndarray, threshold: float) -> dict:
    """Calculate classification metrics for one probability threshold."""
    predictions = (probabilities >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y_true, predictions, labels=[0, 1]).ravel()
    positive_rate = float(np.mean(y_true))
    has_both_classes = np.unique(y_true).size == 2
    return {
        "threshold": float(threshold),
        "precision": float(precision_score(y_true, predictions, zero_division=0)),
        "recall": float(recall_score(y_true, predictions, zero_division=0)),
        "f1": float(f1_score(y_true, predictions, zero_division=0)),
        "false_alarm_rate": float(fp / (fp + tn)) if tn + fp else float("nan"),
        "roc_auc": float(roc_auc_score(y_true, probabilities)) if has_both_classes else float("nan"),
        "pr_auc": float(average_precision_score(y_true, probabilities)),
        "true_negatives": int(tn),
        "false_positives": int(fp),
        "false_negatives": int(fn),
        "true_positives": int(tp),
        "always_alarm_f1": float(2 * positive_rate / (1 + positive_rate)),
    }


def evaluate_temporal_holdout(
    df: pd.DataFrame,
    train_fraction: float = 0.65,
    test_fraction: float = 0.20,
    purge_minutes: float = 5.0,
    fixed_threshold: float = 0.60,
    threshold_min: float = 0.05,
    threshold_max: float = 1.00,
    threshold_step: float = 0.01,
) -> tuple[dict, pd.DataFrame]:
    """Tune an alarm threshold on an earlier validation block and test once later.

    The timestamp quantiles define chronological boundaries. A purge interval
    separates each block so forward-looking target windows cannot overlap.
    """
    if not 0 < train_fraction < 1 or not 0 < test_fraction < 1:
        raise ValueError("train_fraction and test_fraction must be between 0 and 1")
    if train_fraction >= 1 - test_fraction:
        raise ValueError("train_fraction must leave a non-empty validation block")
    if purge_minutes < 0:
        raise ValueError("purge_minutes must be non-negative")
    if not 0 <= fixed_threshold <= 1:
        raise ValueError("fixed_threshold must be between 0 and 1")
    if not 0 <= threshold_min < threshold_max <= 1 or threshold_step <= 0:
        raise ValueError("threshold search bounds or step are invalid")
    if "timestamp" not in df or "imminent_failure" not in df:
        raise ValueError("DataFrame must include timestamp and imminent_failure")

    timestamps = pd.to_numeric(df["timestamp"], errors="coerce")
    if timestamps.isna().any() or not np.isfinite(timestamps).all():
        raise ValueError("timestamp must contain finite numeric Unix seconds")

    first_boundary = float(timestamps.quantile(train_fraction))
    test_boundary = float(timestamps.quantile(1 - test_fraction))
    purge_seconds = purge_minutes * 60
    train_mask = timestamps < first_boundary - purge_seconds
    validation_mask = (
        (timestamps >= first_boundary)
        & (timestamps < test_boundary - purge_seconds)
    )
    test_mask = timestamps >= test_boundary
    if not train_mask.any() or not validation_mask.any() or not test_mask.any():
        raise ValueError("Chronological split produced an empty data block")

    X_train, y_train = get_features_and_target(df.loc[train_mask])
    X_validation, y_validation = get_features_and_target(df.loc[validation_mask])
    validation_model = train_model(X_train, y_train)
    validation_probabilities = predict_probabilities(
        validation_model, X_validation
    )
    thresholds = np.arange(
        threshold_min, threshold_max + threshold_step / 2, threshold_step
    )
    selected_threshold = float(max(
        thresholds,
        key=lambda value: f1_score(
            y_validation,
            validation_probabilities >= value,
            zero_division=0,
        ),
    ))

    final_train_mask = timestamps < test_boundary - purge_seconds
    X_final_train, y_final_train = get_features_and_target(
        df.loc[final_train_mask]
    )
    X_test, y_test = get_features_and_target(df.loc[test_mask])
    final_model = train_model(X_final_train, y_final_train)
    test_probabilities = predict_probabilities(final_model, X_test)

    test_metrics = {
        "fixed_threshold": _binary_metrics(
            y_test, test_probabilities, fixed_threshold
        ),
        "validation_selected_threshold": _binary_metrics(
            y_test, test_probabilities, selected_threshold
        ),
    }
    predictions = df.loc[test_mask].copy()
    predictions["failure_probability"] = test_probabilities
    predictions["alarm_fixed_threshold"] = (
        test_probabilities >= fixed_threshold
    ).astype(int)
    predictions["alarm_validation_threshold"] = (
        test_probabilities >= selected_threshold
    ).astype(int)

    summary = {
        "model_family": MODEL_FAMILY,
        "selection_note": (
            "ExtraTrees was selected after exploratory comparisons that included "
            "the final time block; these test metrics are not an unbiased "
            "confirmatory estimate."
        ),
        "train_fraction": train_fraction,
        "test_fraction": test_fraction,
        "purge_minutes": purge_minutes,
        "validation_selected_threshold": selected_threshold,
        "split_rows": {
            "train_for_validation": int(train_mask.sum()),
            "validation": int(validation_mask.sum()),
            "train_for_final_model": int(final_train_mask.sum()),
            "test": int(test_mask.sum()),
        },
        "test_positive_rate": float(y_test.mean()),
        "test_metrics": test_metrics,
    }
    return summary, predictions


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate CPU failure prediction on a later chronological block."
    )
    parser.add_argument("--cpu-data", default=DEFAULT_COMP2_CSV)
    parser.add_argument("--output-dir", default="outputs")
    parser.add_argument("--lead-time", type=int, default=5)
    parser.add_argument("--purge-minutes", type=float, default=5.0)
    parser.add_argument("--fixed-threshold", type=float, default=0.60)
    args = parser.parse_args()

    cpu_df = load_cpu_features(args.cpu_data, lead_time_minutes=args.lead_time)
    summary, predictions = evaluate_temporal_holdout(
        cpu_df,
        purge_minutes=args.purge_minutes,
        fixed_threshold=args.fixed_threshold,
    )
    os.makedirs(args.output_dir, exist_ok=True)
    summary_path = os.path.join(args.output_dir, "temporal_holdout_metrics.json")
    predictions_path = os.path.join(
        args.output_dir, "temporal_holdout_predictions.csv"
    )
    with open(summary_path, "w", encoding="utf-8") as output:
        json.dump(summary, output, indent=2, allow_nan=True)
    predictions.to_csv(predictions_path, index=False)
    logger.info("Saved temporal holdout metrics to %s", summary_path)
    logger.info("Saved temporal holdout predictions to %s", predictions_path)
    print(json.dumps(summary, indent=2, allow_nan=True))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
