"""
validation.py — Cross-Validation & Generalization Verification Engine
=====================================================================
Implements Leave-One-Project-Out (LOPO) cross-validation to evaluate model
generalization to unseen microservice project environments without data leakage.

Methodology:
  - Multi-Project LOPO: Iteratively holds out each project environment as an unseen test fold,
    training the model strictly on the remaining projects using Component 2 features only.
  - Single-Project Fallback: In single-project scenarios where multiple projects are not present,
    automatically falls back to an 80/20 train/test stratified split.
  - Evaluation Metrics: Computes Precision, Recall, F1-Score, and False Alarm Rate (FAR),
    along with confusion matrix parameters (TP, FP, TN, FN).
"""

import pandas as pd
import numpy as np
import os
import logging
from sklearn.metrics import (
    average_precision_score,
    confusion_matrix,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
)
from src.model import train_model, predict_probabilities, get_features_and_target, COMP2_CPU_FEATURE_COLS, TARGET_COL

logger = logging.getLogger(__name__)


def _fold_metrics(
    test_project: str,
    n_train: int,
    y_train: pd.Series,
    y_true: pd.Series,
    y_prob: np.ndarray,
    y_pred: pd.Series,
) -> dict:
    """Return fold metrics alongside the always-alarm reference for context."""
    y_true_values = np.asarray(y_true).astype(int)
    y_pred_values = np.asarray(y_pred).astype(int)
    prevalence = float(y_true_values.mean()) if len(y_true_values) else float("nan")
    tn, fp, fn, tp = confusion_matrix(
        y_true_values, y_pred_values, labels=[0, 1]
    ).ravel()
    has_both_classes = np.unique(y_true_values).size == 2
    return {
        "test_project": test_project,
        "n_train": int(n_train),
        "n_test": int(len(y_true_values)),
        "train_positive_rate": float(np.asarray(y_train).mean()),
        "positive_rate": prevalence,
        "precision": precision_score(y_true_values, y_pred_values, zero_division=0),
        "recall": recall_score(y_true_values, y_pred_values, zero_division=0),
        "f1_score": f1_score(y_true_values, y_pred_values, zero_division=0),
        "false_alarm_rate": float(fp / (tn + fp)) if (tn + fp) else float("nan"),
        "roc_auc": (
            float(roc_auc_score(y_true_values, y_prob))
            if has_both_classes else float("nan")
        ),
        "pr_auc": (
            float(average_precision_score(y_true_values, y_prob))
            if has_both_classes else float("nan")
        ),
        "always_alarm_f1": (
            float(2 * prevalence / (1 + prevalence))
            if np.isfinite(prevalence) else float("nan")
        ),
        "always_alarm_far": 1.0 if (y_true_values == 0).any() else float("nan"),
        "true_negatives": int(tn),
        "false_positives": int(fp),
        "false_negatives": int(fn),
        "true_positives": int(tp),
    }


def run_lopo_cross_validation(
    merged_df: pd.DataFrame,
    alarm_threshold: float = 0.6
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """
    Executes Leave-One-Project-Out (LOPO) Cross-Validation over the telemetry dataset.

    Function Purpose:
      - Validates whether the CPU spike prediction model generalizes accurately to completely
        unseen microservice deployments.
      - Enforces strict architectural separation:
          * Trains exclusively on the 10 Component 2 CPU/Queue metrics.
          * Component 3 memory predictions are excluded from feature vectors during training,
            but preserved in the output prediction records for downstream multi-channel decision analysis.
      - Iterates through each project fold:
          1. Splits data into train_df (all other projects) and test_df (held-out project).
          2. Trains a fresh Random Forest model on train_df.
          3. Generates probability predictions and applies alarm_threshold on test_df.
          4. Computes performance metrics: Precision, Recall, F1, False Alarm Rate (FAR),
             and confusion matrix tallies.
      - Fallback mechanism: If only a single project is available, performs an 80/20 train/test split.

    Parameters:
      merged_df (pd.DataFrame): Merged telemetry dataset containing features, labels, and project IDs.
      alarm_threshold (float): Probability threshold for activating failure alarms (default: 0.6).

    Returns:
      tuple[pd.DataFrame, pd.DataFrame]:
        - lopo_results_df (pd.DataFrame): Fold-by-fold validation performance metrics.
        - all_preds_df (pd.DataFrame): Combined predictions across all test folds.
    """
    # 1. Ensure project_id is present in dataframe
    if "project_id" not in merged_df.columns:
        merged_df["project_id"] = "Proj_01"
    projects = merged_df["project_id"].unique()
    logger.info(f"Starting LOPO CV across {len(projects)} projects with {len(COMP2_CPU_FEATURE_COLS)} Comp2 CPU features...")

    fold_metrics = []
    all_preds_list = []

    # 2. Case A: Single Project Detected -> Fallback to Stratified 80/20 Train/Test Split
    if len(projects) == 1:
        logger.info("Single project detected - using 80/20 train/test split instead of LOPO")
        from sklearn.model_selection import train_test_split

        train_df, test_df = train_test_split(
            merged_df.copy(),
            test_size=0.2,
            random_state=42,
            stratify=merged_df.get(TARGET_COL, None)
        )

        # Extract features and targets strictly using Comp2 metrics
        X_train, y_train = get_features_and_target(train_df, TARGET_COL)
        X_test, y_test = get_features_and_target(test_df, TARGET_COL)

        # Train model on 80% train split
        model = train_model(X_train, y_train, random_state=42)

        # Generate predictions on 20% test split
        test_probs = predict_probabilities(model, X_test)
        test_df["cpu_failure_prob"] = test_probs
        test_df["cpu_alarm"] = (test_probs >= alarm_threshold).astype(int)

        # Preserve memory prediction context for downstream decision analysis
        if "memory_prob" in test_df.columns:
            test_df["memory_leak_prob"] = test_df["memory_prob"]
        elif "memory_leak_prob" not in test_df.columns:
            test_df["memory_leak_prob"] = 0.0

        all_preds_list.append(test_df)

        y_pred = test_df["cpu_alarm"]
        y_true = y_test.astype(int)
        metrics = _fold_metrics(
            "80/20-split", len(train_df), y_train, y_true, test_probs, y_pred
        )
        fold_metrics.append(metrics)
        logger.info(
            "80/20 Split - F1: %.4f, Precision: %.4f, Recall: %.4f, FAR: %.4f",
            metrics["f1_score"], metrics["precision"], metrics["recall"],
            metrics["false_alarm_rate"],
        )

    # 3. Case B: Multi-Project Environment -> Standard Leave-One-Project-Out Cross-Validation
    else:
        for test_proj in sorted(projects):
            logger.info(f"--- FOLD: Testing on unseen project {test_proj} ---")

            # Hold out test_proj; train on all remaining projects
            train_df = merged_df[merged_df["project_id"] != test_proj].copy()
            test_df = merged_df[merged_df["project_id"] == test_proj].copy()

            if train_df.empty or test_df.empty:
                logger.warning(f"Skipping fold {test_proj}: empty train/test split")
                continue

            # Extract feature matrices and target labels
            X_train, y_train = get_features_and_target(train_df, TARGET_COL)
            X_test, y_test = get_features_and_target(test_df, TARGET_COL)

            # Fit model on training fold
            model = train_model(X_train, y_train, random_state=42)

            # Predict on unseen project fold
            test_probs = predict_probabilities(model, X_test)
            test_df = test_df.copy()
            test_df["cpu_failure_prob"] = test_probs
            test_df["cpu_alarm"] = (test_probs >= alarm_threshold).astype(int)

            if "memory_prob" in test_df.columns:
                test_df["memory_leak_prob"] = test_df["memory_prob"]
            elif "memory_leak_prob" not in test_df.columns:
                test_df["memory_leak_prob"] = 0.0

            all_preds_list.append(test_df)

            y_pred = test_df["cpu_alarm"]
            y_true = y_test.astype(int)
            metrics = _fold_metrics(
                str(test_proj), len(train_df), y_train, y_true, test_probs, y_pred
            )
            fold_metrics.append(metrics)
            logger.info(
                "Fold %s - F1: %.4f, Precision: %.4f, Recall: %.4f, FAR: %.4f, "
                "ROC-AUC: %s, PR-AUC: %s",
                test_proj, metrics["f1_score"], metrics["precision"],
                metrics["recall"], metrics["false_alarm_rate"],
                metrics["roc_auc"], metrics["pr_auc"],
            )

    # 4. Aggregate results across all folds
    lopo_results_df = pd.DataFrame(fold_metrics)
    all_preds_df = pd.concat(all_preds_list, ignore_index=True) if all_preds_list else pd.DataFrame()

    # Sort concatenated predictions temporally per service
    sort_cols = [c for c in ["service_name", "project_id", "timestamp", "timestamp_dt"] if c in all_preds_df.columns]
    if sort_cols:
        all_preds_df = all_preds_df.sort_values(by=sort_cols).reset_index(drop=True)

    # 5. Log comprehensive summary across all validation folds
    if len(lopo_results_df) > 0:
        logger.info("=== LOPO CV OVERALL SUMMARY ===")
        logger.info(f"Mean F1:        {lopo_results_df['f1_score'].mean():.4f}")
        logger.info(f"Mean Precision: {lopo_results_df['precision'].mean():.4f}")
        logger.info(f"Mean Recall:    {lopo_results_df['recall'].mean():.4f}")
        logger.info(f"Mean FAR:       {lopo_results_df['false_alarm_rate'].mean():.4f}")
        logger.info(f"Mean ROC-AUC:   {lopo_results_df['roc_auc'].mean():.4f}")
        logger.info(f"Mean PR-AUC:    {lopo_results_df['pr_auc'].mean():.4f}")
        logger.info(f"F1 Variance:    {lopo_results_df['f1_score'].var():.4f}")
    else:
        logger.warning("LOPO CV produced no folds (single project or empty)")

    return lopo_results_df, all_preds_df


def save_validation_results(
    lopo_results_df: pd.DataFrame,
    all_preds_df: pd.DataFrame,
    output_dir: str = "outputs"
) -> None:
    """
    Saves cross-validation metrics and full out-of-fold prediction records to CSV files.

    Function Purpose:
      - Ensures the destination output directory exists.
      - Writes fold metrics to `outputs/lopo_results.csv`.
      - Writes complete out-of-fold predictions to `outputs/cpu_predictions.csv` for use
        by the MTTA analyzer and visualization engine.

    Parameters:
      lopo_results_df (pd.DataFrame): Validation metrics per project fold.
      all_preds_df (pd.DataFrame): Record-level prediction dataframe.
      output_dir (str): Target directory for artifact generation (default: 'outputs').
    """
    os.makedirs(output_dir, exist_ok=True)
    lopo_path = os.path.join(output_dir, "lopo_results.csv")
    preds_path = os.path.join(output_dir, "cpu_predictions.csv")
    
    # Save CSV outputs
    lopo_results_df.to_csv(lopo_path, index=False)
    all_preds_df.to_csv(preds_path, index=False)
    
    logger.info(f"Saved LOPO results to {lopo_path}")
    logger.info(f"Saved CPU predictions ({len(all_preds_df)} rows) to {preds_path}")


if __name__ == "__main__":
    from src.ingestion import (
        load_cpu_features, load_memory_predictions, merge_datasets,
        DEFAULT_COMP2_CSV, DEFAULT_COMP3_CSV,
    )

    logging.basicConfig(level=logging.INFO)
    try:
        cpu = load_cpu_features(DEFAULT_COMP2_CSV, lead_time_minutes=5)
        mem = load_memory_predictions(DEFAULT_COMP3_CSV)
        merged = merge_datasets(cpu, mem)
        lopo_results, all_preds = run_lopo_cross_validation(merged)
        save_validation_results(lopo_results, all_preds)
    except Exception as e:
        logger.error(f"Validation self-test failed: {e}", exc_info=True)
