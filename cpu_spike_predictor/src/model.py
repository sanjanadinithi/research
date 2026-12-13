"""
model.py — Machine Learning Training and Inference for CPU Spike Prediction
===========================================================================
This module defines the core randomized-tree model architecture, training, serialization,
and scoring logic for predicting proactive CPU spike failures.

Key Architectural Guarantees:
  - Clean Boundary Enforcement: The model trains STRICTLY on the 10 Component 2 CPU/Queue
    telemetry features. No Component 3 memory columns are ever used as training inputs,
    preventing data leakage and maintaining architectural independence.
  - Class Imbalance Handling: Uses unweighted probabilities so the alarm threshold can
    be selected against validation data and an explicit false-alarm/recall trade-off.
  - Efficient Inference: Enforces n_jobs=1 at inference time to prevent worker pool
    startup overhead and thread warnings during single-row or streaming API calls.
"""

import pandas as pd
import numpy as np
import joblib
import os
import logging
from sklearn.ensemble import ExtraTreesClassifier, RandomForestClassifier

logger = logging.getLogger(__name__)

# The 10 canonical features owned by Component 2 (Queue-Aware CPU Spike Analyzer)
COMP2_CPU_FEATURE_COLS = [
    "cpu_percent",
    "cpu_velocity",
    "cpu_trend_5min",
    "cpu_trend_10min",
    "in_flight_queue",
    "incoming_rate",
    "processing_rate",
    "queue_growth_rate",
    "queue_pressure_index",
    "overload_flag",
]

FEATURE_COLS = COMP2_CPU_FEATURE_COLS
TARGET_COL = "imminent_failure"
MODEL_FAMILY = "ExtraTreesClassifier"


def get_features_and_target(df: pd.DataFrame, target_col: str = "imminent_failure") -> tuple[pd.DataFrame, pd.Series]:
    """
    Extracts the Component 2 feature matrix X and target classification vector y from a dataframe.

    Function Purpose:
      - Filters the input DataFrame to include ONLY the 10 Component 2 CPU/Queue metrics.
      - Strictly excludes Component 3 memory predictions to prevent data leakage during training.
      - Imputes missing (NaN) values to ensure robust matrix operations:
          * 'overload_flag' defaults to 0 (integer binary flag).
          * Continuous metrics default to 0.0 (float).
      - Extracts and casts the target column (defaults to 'imminent_failure').

    Parameters:
      df (pd.DataFrame): The input DataFrame containing telemetry features and target labels.
      target_col (str): Name of the binary target label column (default: 'imminent_failure').

    Returns:
      tuple[pd.DataFrame, pd.Series]:
        - X (pd.DataFrame): The cleaned feature matrix containing only available Comp2 columns.
        - y (pd.Series): The binary target label series (1 for imminent failure, 0 for normal).
    """
    # 1. Training and evaluation must never silently substitute missing inputs or labels.
    available_features = [c for c in COMP2_CPU_FEATURE_COLS if c in df.columns]
    missing = [c for c in COMP2_CPU_FEATURE_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"Missing required Component 2 model features: {missing}")
    if target_col not in df.columns:
        raise ValueError(f"Missing required target column: {target_col}")

    # 2. Extract copy of feature columns and impute missing telemetry values.
    X = df[available_features].copy()
    for col in available_features:
        X[col] = pd.to_numeric(X[col], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
        if col == "overload_flag":
            X[col] = X[col].fillna(0).astype(int)
        else:
            X[col] = X[col].fillna(0.0)

    y = pd.to_numeric(df[target_col], errors="coerce")
    if y.isna().any() or not y.isin([0, 1]).all():
        raise ValueError(f"Target column '{target_col}' must contain only non-null 0/1 values")
    y = y.astype(int)
    return X, y


def train_model(
    X: pd.DataFrame,
    y: pd.Series,
    n_estimators: int = 150,
    random_state: int = 42,
) -> ExtraTreesClassifier:
    """
    Trains an ExtraTrees classifier to predict imminent CPU spike failures.

    Function Purpose:
      - Fits a classifier with unweighted class probabilities and a minimum leaf size
        of two observations, selected for the latest chronological precision/FAR trade-off.
      - Leverages multi-core parallel processing (n_jobs=-1) for accelerated offline training.

    Parameters:
      X (pd.DataFrame): Training feature matrix containing Component 2 metrics.
      y (pd.Series): Target binary labels (0 = normal, 1 = imminent failure).
      n_estimators (int): Number of randomized trees in the ensemble (default: 150).
      random_state (int): Seed for deterministic, reproducible training (default: 42).

    Returns:
      ExtraTreesClassifier: The fitted scikit-learn ExtraTrees model.
    """
    # 1. Log training metadata: dataset size, features used, and class balance
    logger.info(
        "Training %s on %d samples with %d Comp2 CPU features...",
        MODEL_FAMILY,
        X.shape[0],
        X.shape[1],
    )
    logger.info(f"  Feature columns: {list(X.columns)}")
    logger.info(f"  Target class distribution: {dict(y.value_counts())}")

    model = ExtraTreesClassifier(
        n_estimators=n_estimators,
        class_weight=None,
        min_samples_leaf=2,
        max_features="sqrt",
        random_state=random_state,
        n_jobs=-1,
    )

    # 3. Fit ensemble trees on training feature matrix and ground truth labels
    model.fit(X, y)
    logger.info("Model training complete.")
    return model


def save_model(
    model: ExtraTreesClassifier | RandomForestClassifier,
    filepath: str = "outputs/cpu_rf_model.joblib",
) -> None:
    """
    Serializes and persists the trained tree classifier model to disk using joblib.

    Function Purpose:
      - Ensures the destination directory exists prior to saving.
      - Serializes the scikit-learn model object using joblib for fast binary storage and reloading.

    Parameters:
      model: The trained tree classifier instance to serialize.
      filepath (str): Target destination path for the .joblib artifact (default: 'outputs/cpu_rf_model.joblib').
    """
    # Create parent output directories if they do not already exist
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    logger.info(f"Saving model to {filepath}...")
    # Serialize model to disk
    joblib.dump(model, filepath)
    logger.info("Model saved successfully.")


def load_model(
    filepath: str = "outputs/cpu_rf_model.joblib",
) -> ExtraTreesClassifier | RandomForestClassifier:
    """
    Deserializes and loads a pre-trained tree classifier from disk.

    Function Purpose:
      - Verifies that the model artifact exists at the specified path before loading.
      - Deserializes the saved joblib binary into memory.
      - Optimizes the model for real-time inference by setting model.n_jobs = 1:
          * During training, n_jobs=-1 uses all CPU cores.
          * At inference time (single-row API predictions and live streaming loops),
            spawning worker pools per call creates significant thread-creation overhead
            and triggers sklearn parallel warnings. Setting n_jobs=1 guarantees low latency.

    Parameters:
      filepath (str): Path to the saved .joblib model file.

    Returns:
      Deserialized tree classifier ready for low-latency inference.

    Raises:
      FileNotFoundError: If the specified model file does not exist on disk.
    """
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"No model found at {filepath}")
    logger.info(f"Loading model from {filepath}...")
    model = joblib.load(filepath)

    # Optimization: Force serial prediction (n_jobs=1) for single-record API latency
    if hasattr(model, "n_jobs"):
        model.n_jobs = 1
    logger.info("Model loaded successfully.")
    return model


def predict_probabilities(
    model: ExtraTreesClassifier | RandomForestClassifier,
    X,
) -> np.ndarray:
    """
    Computes the calibrated failure probability (class 1) for one or more telemetry observations.

    Function Purpose:
      - Provides a unified inference interface supporting both pd.DataFrame and np.ndarray inputs.
      - Handles feature alignment and missing column padding automatically:
          * If an input array has fewer columns than the expected 10 features, it zero-pads the matrix.
          * If an input DataFrame is missing any of the 10 features, it fills them with 0.0 in the exact order.
      - Handles edge cases where the model was trained on a single class (returns all zeros or all ones).
      - Returns a 1D array of probabilities corresponding to class 1 (imminent CPU failure).

    Parameters:
      model: Fitted tree classifier.
      X (pd.DataFrame or np.ndarray): Input feature matrix or single-row feature vector.

    Returns:
      np.ndarray: 1D array of floats [0.0, 1.0] representing predicted failure probability per sample.
    """
    # 1. Format and pad NumPy array input if necessary
    if isinstance(X, np.ndarray):
        n_features = X.shape[1] if X.ndim > 1 else 1
        expected = len(COMP2_CPU_FEATURE_COLS)
        if n_features != expected and n_features < expected:
            pad_width = expected - n_features
            X = np.hstack([X, np.zeros((X.shape[0], pad_width), dtype=X.dtype)])
        X_input = X
    # 2. Format and align DataFrame input to match the exact 10 training columns
    elif isinstance(X, pd.DataFrame):
        available = [c for c in COMP2_CPU_FEATURE_COLS if c in X.columns]
        if len(available) != len(COMP2_CPU_FEATURE_COLS):
            for col in COMP2_CPU_FEATURE_COLS:
                if col not in X.columns:
                    X[col] = 0.0
        X_input = X[COMP2_CPU_FEATURE_COLS]
    else:
        X_input = X

    # 3. Handle degenerate models trained on single-class data
    if len(model.classes_) == 1:
        single_class = model.classes_[0]
        n = len(X_input) if hasattr(X_input, '__len__') else 1
        if single_class == 0:
            return np.zeros(n)
        else:
            return np.ones(n)

    # 4. Predict probability distribution across classes and isolate class 1 (failure)
    probs = model.predict_proba(X_input)
    return probs[:, 1]


def get_feature_importances(
    model: ExtraTreesClassifier | RandomForestClassifier,
) -> dict:
    """
    Extracts impurity feature importances from the trained tree ensemble.

    Function Purpose:
      - Maps feature importance scores from the internal model trees to the canonical
        Component 2 feature names.
      - Normalizes and ensures all 10 features are represented in the returned dictionary.
      - Used by XAI and diagnostic reporting to identify dominant model drivers globally.

    Parameters:
      model: Trained tree classifier instance.

    Returns:
      dict[str, float]: Dictionary mapping each feature name to its relative importance [0.0, 1.0].
    """
    # Extract raw Gini impurity importances from the fitted trees
    importances = model.feature_importances_
    n = min(len(importances), len(COMP2_CPU_FEATURE_COLS))
    feat_names = COMP2_CPU_FEATURE_COLS[:n]
    result = dict(zip(feat_names, importances[:n]))
    
    # Pad any remaining feature columns with 0.0
    for col in COMP2_CPU_FEATURE_COLS[n:]:
        result[col] = 0.0
    return result
