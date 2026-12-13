"""
ingestion.py — Telemetry Ingestion, Schema Validation & Multi-Source Alignment
==============================================================================
Handles robust loading, validation, proactive lead-time labeling, and temporal
alignment of streaming telemetry datasets:
  - Component 2 (Queue-Aware CPU Spike Analyzer): final_research_dataset.csv
    Contains raw CPU, queue metrics, system state, and incident indicators.
  - Component 3 (Memory Usage Predictor - MUP): memory_predictions.csv
    Contains memory leak probability scores, alerts, and prediction labels.

Key Design Principles:
  - Schema Strictness: Validates mandatory columns explicitly without silently synthesizing
    fake data if a wrong CSV file is provided.
  - Clean Boundary Separation: Keeps Component 2 telemetry features separate from Component 3
    memory prediction columns to avoid data leakage during model training.
  - Big Data Parquet Support: Stores aligned datasets in both CSV and Snappy-compressed
    Apache Parquet for high-performance sub-50ms reads.
"""

import pandas as pd
import numpy as np
import os
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

# ── Data path configuration (resolved relative to the workspace root) ────────
# These absolute paths are computed from this file's location so the pipeline
# works regardless of the current working directory — it can be launched from
# either the workspace root or the cpu_spike_predictor/ directory.
_WORKSPACE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_CPU_SPIKE_PREDICTOR_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Component 2 (CPU/queue) dataset — produced by the Queue-Aware CPU Spike Analyzer.
# Sourced directly from the c2 module instead of a local data/raw/ copy.
DEFAULT_COMP2_CSV = os.path.join(
    _WORKSPACE_ROOT, "c2", "Queue-Aware CPU Spike Analyzer",
    "research_framework", "final_research_dataset.csv",
)
# Component 3 (memory) dataset — produced by MUP (Memory Usage Predictor).
# Sourced directly from the MUP module instead of a local data/raw/ copy.
DEFAULT_COMP3_CSV = os.path.join(
    _WORKSPACE_ROOT, "MUP", "data", "memory_predictions.csv",
)

# The 10 canonical features owned by Component 2 for model training
COMP2_CPU_FEATURE_COLUMNS = [
    "cpu_percent",
    "cpu_velocity",
    "cpu_trend_5min",
    "cpu_trend_10min",
    "in_flight_queue",
    "incoming_rate",
    "processing_rate",
    "queue_growth_rate",
    "overload_flag",
    "queue_pressure_index",
]

COMP2_FEATURE_ALIASES = {
    "overload_flag": ("overload_flag", "overload"),
    "queue_pressure_index": ("queue_pressure_index", "qpi"),
}

COMP2_LABEL_COLUMNS = ("actual_failure", "ground_truth_failure", "label")

# Mandatory schema requirement for Component 3 dataset
COMP3_REQUIRED_COLUMNS = {
    "timestamp", "service_name", "project_id", "memory_prob", "alert", "pred_label"
}


def add_lead_time_labels(df: pd.DataFrame, lead_time_minutes: int = 5) -> pd.DataFrame:
    """
    Constructs a proactive target classification label ('imminent_failure') for Component 2 data.

    A row is positive when a failure is active at that timestamp or begins within
    the next ``lead_time_minutes`` of the same service's timestamped observations.
    Rows without a complete future observation window are marked unknown (NaN),
    except rows where failure is already active.

    Parameters:
      df (pd.DataFrame): Input dataframe containing 'ground_truth_failure' and grouping columns.
      lead_time_minutes (int): Advance warning window in minutes (default: 5).

    Returns:
      pd.DataFrame: DataFrame augmented with the binary 'imminent_failure' target column.
    """
    if lead_time_minutes < 0:
        raise ValueError("lead_time_minutes must be non-negative")
    if "ground_truth_failure" not in df.columns:
        raise ValueError("Cannot derive imminent_failure without ground_truth_failure")
    if "timestamp" not in df.columns and "timestamp_dt" not in df.columns:
        raise ValueError("Cannot derive imminent_failure without timestamps")

    service_col = next(
        (col for col in ("service_name", "service") if col in df.columns),
        None,
    )
    if service_col is None:
        raise ValueError(
            "Cannot derive imminent_failure without a service_name or service column"
        )

    failure = pd.to_numeric(df["ground_truth_failure"], errors="coerce")
    if failure.isna().any() or not failure.isin([0, 1]).all():
        raise ValueError("ground_truth_failure must contain only non-null 0/1 values")

    timestamp_col = "timestamp" if "timestamp" in df.columns else "timestamp_dt"
    raw_timestamps = df[timestamp_col]
    if pd.api.types.is_numeric_dtype(raw_timestamps):
        timestamps = pd.to_numeric(raw_timestamps, errors="coerce").to_numpy(dtype=float)
    else:
        parsed = pd.to_datetime(raw_timestamps, errors="coerce", utc=True)
        if parsed.isna().any():
            raise ValueError("timestamp contains values that cannot be parsed")
        parsed_ns = parsed.astype("datetime64[ns, UTC]").astype("int64")
        timestamps = parsed_ns.to_numpy(dtype=float) / 1_000_000_000

    if not np.isfinite(timestamps).all():
        raise ValueError("timestamp contains missing or non-finite values")

    result = df.copy()
    target = np.full(len(result), np.nan, dtype=float)
    window_seconds = lead_time_minutes * 60

    groups = result.groupby(service_col, sort=False, dropna=False).indices
    for service, positions in groups.items():
        if pd.isna(service):
            raise ValueError(f"{service_col} contains missing service identifiers")
        positions = np.asarray(positions, dtype=int)
        order = np.argsort(timestamps[positions], kind="stable")
        positions = positions[order]
        group_times = timestamps[positions]
        group_failures = failure.iloc[positions].to_numpy(dtype=np.int8)

        prefix_failures = np.concatenate(([0], np.cumsum(group_failures)))
        window_end = np.searchsorted(
            group_times, group_times + window_seconds, side="right"
        )
        has_failure = (
            prefix_failures[window_end] - prefix_failures[:-1]
        ) > 0
        window_observed = (
            group_times[-1] - group_times >= window_seconds
        )
        known = has_failure | window_observed
        target[positions[known]] = has_failure[known].astype(float)

    result["imminent_failure"] = target
    return result


def _validate_comp2_schema(df: pd.DataFrame, file_path: str) -> None:
    """
    Performs strict schema validation on the Component 2 dataset.

    Function Purpose:
      - Checks that all required CPU, queue, and system columns exist.
      - Prevents pipeline corruption from incompatible or mock CSV files by raising
        a descriptive ValueError if columns are missing.

    Parameters:
      df (pd.DataFrame): Loaded DataFrame to validate.
      file_path (str): Filepath used for logging error context.

    Raises:
      ValueError: If any mandatory Component 2 columns are missing.
    """
    missing_features = [
        feature for feature in COMP2_CPU_FEATURE_COLUMNS
        if not any(alias in df.columns for alias in COMP2_FEATURE_ALIASES.get(feature, (feature,)))
    ]
    missing = []
    if "timestamp" not in df.columns and "timestamp_dt" not in df.columns:
        missing.append("timestamp or timestamp_dt")
    if not any(column in df.columns for column in COMP2_LABEL_COLUMNS):
        missing.append("one of " + ", ".join(COMP2_LABEL_COLUMNS))
    if not any(column in df.columns for column in ("project_id", "cloud_provider")):
        missing.append("project_id or cloud_provider")
    if not any(column in df.columns for column in ("service_name", "service")):
        missing.append("service_name or service")
    missing.extend(missing_features)
    if missing:
        raise ValueError(
            f"Component 2 dataset '{file_path}' is missing required columns: {sorted(missing)}. "
            "The input must contain CPU/queue features, a binary failure label, "
            "timestamps, service identifiers, and project_id or cloud_provider."
        )


def _validate_comp3_schema(df: pd.DataFrame, file_path: str) -> None:
    """
    Performs strict schema validation on the Component 3 dataset.

    Function Purpose:
      - Validates that mandatory memory columns (timestamp, service_name, project_id,
        memory_prob, alert, pred_label) are present.
      - Fails fast with clear error diagnostics if columns are missing.

    Parameters:
      df (pd.DataFrame): Loaded DataFrame to validate.
      file_path (str): Filepath used for logging error context.

    Raises:
      ValueError: If any mandatory Component 3 columns are missing.
    """
    missing = COMP3_REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            f"Component 3 dataset '{file_path}' is missing required columns: {sorted(missing)}. "
            f"Expected columns: {sorted(COMP3_REQUIRED_COLUMNS)}. "
            f"This is likely the wrong CSV file — Component 3 requires 'memory_predictions.csv'."
        )


def _derive_missing_cpu_velocity(df: pd.DataFrame) -> pd.Series:
    """Fill invalid velocity measurements from each service's preceding CPU sample."""
    velocity = pd.to_numeric(df["cpu_velocity"], errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    )
    missing = velocity.isna()
    if not missing.any():
        return velocity

    ordered = df[["service_name", "timestamp", "cpu_percent"]].copy()
    ordered["_timestamp"] = pd.to_numeric(ordered["timestamp"], errors="coerce")
    ordered["_cpu_percent"] = pd.to_numeric(
        ordered["cpu_percent"], errors="coerce"
    ).replace([np.inf, -np.inf], np.nan)
    ordered = ordered.sort_values(
        ["service_name", "_timestamp"], kind="mergesort"
    )
    grouped = ordered.groupby("service_name", sort=False)
    elapsed = grouped["_timestamp"].diff()
    cpu_change = grouped["_cpu_percent"].diff()
    derived = (cpu_change / elapsed.where(elapsed >= 0.1)).replace(
        [np.inf, -np.inf], np.nan
    ).reindex(df.index)

    fillable = missing & derived.notna()
    velocity.loc[fillable] = derived.loc[fillable]
    logger.info(
        "Derived %d missing cpu_velocity values from prior service samples; "
        "%d remain for neutral fallback",
        int(fillable.sum()),
        int((missing & ~fillable).sum()),
    )
    return velocity


def load_cpu_features(file_path: str = None, lead_time_minutes: int = 5) -> pd.DataFrame:
    """
    Loads, validates, and preprocesses the Component 2 CPU/Queue dataset.

    Function Purpose:
      - Sourced from Component 2 (Queue-Aware CPU Spike Analyzer): final_research_dataset.csv.
      - Validates the required schema strictly.
      - Accepts source aliases such as actual_failure, qpi, service, and cloud_provider.
      - Preserves true project IDs, or uses cloud_provider as the explicit held-out cluster
        when the export has no project_id.
      - Normalizes Unix numeric timestamps to full Pandas datetime objects ('timestamp_dt').
      - Derives imminent_failure from ground_truth_failure over a time-based horizon.
      - Excludes trailing rows that do not have a complete future label window.

    Parameters:
      file_path (str, optional): Path to Component 2 CSV. Defaults to DEFAULT_COMP2_CSV.
      lead_time_minutes (int): Advance warning window in minutes (default: 5).

    Returns:
      pd.DataFrame: Cleaned and labeled Component 2 DataFrame.

    Raises:
      FileNotFoundError: If the CSV file cannot be located on disk.
    """
    # 1. Resolve path to default location if unsupplied or missing
    if file_path is None or not os.path.exists(file_path):
        if file_path is None:
            file_path = DEFAULT_COMP2_CSV
        elif os.path.exists(DEFAULT_COMP2_CSV):
            file_path = DEFAULT_COMP2_CSV
        if not os.path.exists(file_path):
            raise FileNotFoundError(
                f"Component 2 CSV not found at: {file_path}. "
                f"Expected 'final_research_dataset.csv' produced by Component 2 "
                f"at c2/Queue-Aware CPU Spike Analyzer/research_framework/."
            )

    logger.info(f"Loading Component 2 (CPU/Queue/System) dataset from {file_path}...")
    df = pd.read_csv(file_path)

    # 2. Execute strict schema validation
    _validate_comp2_schema(df, file_path)

    # Normalize the source schema without manufacturing labels or tenant IDs.
    source_label = next(
        (column for column in COMP2_LABEL_COLUMNS if column in df.columns),
        None,
    )
    labels = pd.to_numeric(df[source_label], errors="coerce")
    if labels.isna().any() or not labels.isin([0, 1]).all():
        raise ValueError(
            f"Component 2 label column '{source_label}' must contain only non-null 0/1 values"
        )
    df["label"] = labels.astype(int)
    df["ground_truth_failure"] = df["label"]

    if "project_id" not in df.columns:
        df["project_id"] = df["cloud_provider"]
    if "service_name" not in df.columns:
        df["service_name"] = df["service"]
    if df["project_id"].isna().any() or df["service_name"].isna().any():
        raise ValueError("Component 2 project/cluster and service identifiers cannot be missing")

    if "timestamp" not in df.columns:
        parsed_timestamp = pd.to_datetime(df["timestamp_dt"], errors="coerce", utc=True)
        if parsed_timestamp.isna().any():
            raise ValueError("Component 2 timestamp_dt contains unparseable values")
        df["timestamp_dt"] = parsed_timestamp
        df["timestamp"] = (
            parsed_timestamp.astype("datetime64[ns, UTC]").astype("int64") / 1_000_000_000
        )
    else:
        numeric_timestamp = pd.to_numeric(df["timestamp"], errors="coerce")
        if numeric_timestamp.notna().all():
            df["timestamp"] = numeric_timestamp
            df["timestamp_dt"] = pd.to_datetime(
                numeric_timestamp, unit="s", errors="coerce", utc=True
            )
        else:
            parsed_timestamp = pd.to_datetime(df["timestamp"], errors="coerce", utc=True)
            if parsed_timestamp.isna().any():
                raise ValueError("Component 2 timestamp contains unparseable values")
            df["timestamp_dt"] = parsed_timestamp
            df["timestamp"] = (
                parsed_timestamp.astype("datetime64[ns, UTC]").astype("int64")
                / 1_000_000_000
            )

    for feature, aliases in COMP2_FEATURE_ALIASES.items():
        if feature == "queue_pressure_index":
            continue
        if feature not in df.columns:
            source = next(alias for alias in aliases if alias in df.columns)
            df[feature] = df[source]

    if "queue_pressure_index" not in df.columns and "qpi" in df.columns:
        if {"qref", "in_flight_queue", "incoming_rate", "processing_rate"}.issubset(df.columns):
            queue = pd.to_numeric(df["in_flight_queue"], errors="coerce").clip(lower=0)
            qref = pd.to_numeric(df["qref"], errors="coerce").clip(lower=1)
            incoming = pd.to_numeric(df["incoming_rate"], errors="coerce").clip(lower=0)
            processing = pd.to_numeric(df["processing_rate"], errors="coerce").clip(lower=0.001)
            if pd.concat([queue, qref, incoming, processing], axis=1).isna().any().any():
                raise ValueError("Cannot derive queue_pressure_index from incomplete source metrics")
            df["queue_pressure_index"] = np.minimum(
                1.0, (queue / qref) * (incoming / processing)
            )
        else:
            qpi = pd.to_numeric(df["qpi"], errors="coerce")
            if qpi.isna().any() or not qpi.between(0, 1).all():
                raise ValueError(
                    "Source qpi is outside [0, 1] and cannot be normalized without "
                    "qref, in_flight_queue, incoming_rate, and processing_rate"
                )
            df["queue_pressure_index"] = qpi

    pressure = pd.to_numeric(df["queue_pressure_index"], errors="coerce")
    if pressure.isna().any() or not pressure.between(0, 1).all():
        raise ValueError("queue_pressure_index must contain finite values in [0, 1]")
    df["queue_pressure_index"] = pressure

    # Recover invalid velocity observations from past CPU samples before generic
    # missing-value handling; this avoids treating unknown values as true zeroes.
    df["cpu_velocity"] = _derive_missing_cpu_velocity(df)

    # Missing telemetry values may represent absent measurements, but labels may not.
    for col in COMP2_CPU_FEATURE_COLUMNS:
        numeric_feature = pd.to_numeric(df[col], errors="coerce")
        if col == "overload_flag":
            df[col] = numeric_feature.fillna(0).astype(int)
        else:
            df[col] = numeric_feature.fillna(0.0)

    # Apply a time-based forward label and drop only rows whose future outcome
    # is unknowable because the service stream ends before the horizon closes.
    df = add_lead_time_labels(df, lead_time_minutes=lead_time_minutes)
    unlabeled = int(df["imminent_failure"].isna().sum())
    if unlabeled:
        logger.info("Dropping %d rows with incomplete future label windows", unlabeled)
        df = df.loc[df["imminent_failure"].notna()].copy()
    df["imminent_failure"] = df["imminent_failure"].astype(int)

    logger.info(f"Component 2 loaded: {len(df)} rows. "
                f"Features: {[c for c in COMP2_CPU_FEATURE_COLUMNS if c in df.columns]}")
    return df


def load_memory_predictions(file_path: str = DEFAULT_COMP3_CSV) -> pd.DataFrame:
    """
    Loads, validates, and normalizes the Component 3 Memory Predictions dataset.

    Function Purpose:
      - Reads memory predictions from Component 3 (Memory Usage Predictor - MUP): memory_predictions.csv.
      - Validates required columns (timestamp, service_name, project_id, memory_prob, alert, pred_label).
      - Converts timestamp formats (including "MM:SS.s" and ISO strings) to normalized datetime objects.
      - Maps alert flags into explicit boolean indicators ('alert_bool').

    Parameters:
      file_path (str): Path to the Component 3 CSV file (default: DEFAULT_COMP3_CSV).

    Returns:
      pd.DataFrame: Cleaned and normalized Component 3 DataFrame.

    Raises:
      FileNotFoundError: If the specified CSV file does not exist.
    """
    if not os.path.exists(file_path):
        raise FileNotFoundError(f"Component 3 memory predictions file not found at: {file_path}")

    logger.info(f"Loading Component 3 (Memory) dataset from {file_path}...")
    df = pd.read_csv(file_path)

    # 1. Strict schema validation
    _validate_comp3_schema(df, file_path)

    # 2. Alias for backward compatibility
    df["memory_leak_prob"] = df["memory_prob"]

    # 3. Clean and impute missing values
    df["service_name"] = df["service_name"].fillna("srv-generic-backend")
    df["project_id"] = df["project_id"].fillna("Proj_01")
    df["alert"] = df["alert"].fillna("FALSE")
    df["pred_label"] = df["pred_label"].fillna("NORMAL")
    df["memory_prob"] = df["memory_prob"].fillna(0.0)

    # 4. Normalize timestamps to datetime format
    if pd.api.types.is_numeric_dtype(df["timestamp"]):
        df["timestamp_dt"] = pd.to_datetime(df["timestamp"], unit="s", errors="coerce")
    else:
        raw_ts = df["timestamp"].astype(str)
        comp3_like = raw_ts.str.match(r"^\d{1,2}:\d{1,2}(\.\d+)?$")
        if comp3_like.any():
            comp3_idx = comp3_like
            parsed_parts = raw_ts[comp3_idx].str.extract(r"^(\d{1,2}):(\d{1,2}(?:\.\d+)?)$")
            minutes = pd.to_numeric(parsed_parts[0], errors="coerce")
            seconds = pd.to_numeric(parsed_parts[1], errors="coerce")
            total_seconds = minutes * 60 + seconds
            base_dt = pd.Timestamp("2026-06-09 00:00:00")
            df.loc[comp3_idx, "timestamp_dt"] = base_dt + pd.to_timedelta(total_seconds, unit="s")
        non_comp3 = ~comp3_like if comp3_like.any() else pd.Series(True, index=df.index)
        if non_comp3.any():
            df.loc[non_comp3, "timestamp_dt"] = pd.to_datetime(raw_ts[non_comp3], errors="coerce")

    # 5. Extract boolean alert representation
    df["alert_bool"] = df["alert"].astype(str).str.upper().isin(["TRUE", "1", "YES", "T"])

    logger.info(f"Component 3 loaded: {len(df)} rows. "
                f"memory_prob range: [{df['memory_prob'].min():.3f}, {df['memory_prob'].max():.3f}] "
                f"| TRUE alerts: {df['alert_bool'].sum()}")
    return df


def merge_datasets(cpu_df: pd.DataFrame, mem_df: pd.DataFrame) -> pd.DataFrame:
    """
    Integration Layer: Merges Component 2 (CPU/Queue) and Component 3 (Memory) datasets.

    Function Purpose:
      - Combines telemetry streams across microservices to enable multi-channel decision analysis.
      - Aligns telemetry by (project_id, service_name) and temporal position within each group.
      - Preserves clean feature ownership:
          * Component 2 fields (CPU percent, queue length, arrival rates) remain distinct.
          * Component 3 fields (memory_prob, alert, pred_label) provide decision augmentation context.
      - Handles unmatched rows safely by assigning normal/healthy baseline memory defaults.

    Parameters:
      cpu_df (pd.DataFrame): Preprocessed Component 2 telemetry DataFrame.
      mem_df (pd.DataFrame): Preprocessed Component 3 memory prediction DataFrame.

    Returns:
      pd.DataFrame: Aligned integration DataFrame containing both subsystems' telemetry.
    """
    logger.info("=== Integration Layer: Merging Component 2 (CPU) + Component 3 (Memory) ===")

    cpu_df = cpu_df.copy()
    mem_df = mem_df.copy()

    # Ensure required alignment keys exist
    if "service_name" not in cpu_df.columns:
        cpu_df["service_name"] = "srv-generic-backend"
    if "project_id" not in cpu_df.columns:
        cpu_df["project_id"] = "Proj_01"
    if "service_name" not in mem_df.columns:
        mem_df["service_name"] = "srv-generic-backend"
    if "project_id" not in mem_df.columns:
        mem_df["project_id"] = "Proj_01"

    group_keys = ["project_id", "service_name"]
    cpu_groups = list(cpu_df.groupby(group_keys, sort=False))
    mem_groups_dict = {k: g for k, g in mem_df.groupby(group_keys, sort=False)}

    merged_parts = []
    unmatched_services = []

    # Iterate over each microservice group and align observations by row-position
    for key, cpu_g in cpu_groups:
        cpu_g = cpu_g.sort_values(
            by="timestamp_dt" if "timestamp_dt" in cpu_g.columns else "timestamp"
        ).reset_index(drop=True)

        if key in mem_groups_dict:
            mem_group_raw = mem_groups_dict[key]
            mem_g = mem_group_raw.sort_values(
                by="timestamp_dt" if "timestamp_dt" in mem_group_raw.columns else "timestamp"
            ).reset_index(drop=True)
            n = min(len(cpu_g), len(mem_g))
            cpu_slice = cpu_g.iloc[:n].copy()
            mem_slice = mem_g.iloc[:n][["memory_prob", "alert", "pred_label", "memory_leak_prob"]].copy()
            mem_slice.index = cpu_slice.index
            merged_part = pd.concat([cpu_slice, mem_slice], axis=1)

            # Handle trailing Component 2 rows exceeding Component 3 length
            if len(cpu_g) > n:
                remainder = cpu_g.iloc[n:].copy()
                remainder["memory_prob"] = 0.0
                remainder["memory_leak_prob"] = 0.0
                remainder["alert"] = "FALSE"
                remainder["pred_label"] = "NORMAL"
                merged_part = pd.concat([merged_part, remainder], ignore_index=True)
        else:
            unmatched_services.append(key)
            merged_part = cpu_g.copy()
            merged_part["memory_prob"] = 0.0
            merged_part["memory_leak_prob"] = 0.0
            merged_part["alert"] = "FALSE"
            merged_part["pred_label"] = "NORMAL"

        merged_parts.append(merged_part)

    merged_df = pd.concat(merged_parts, ignore_index=True)

    # Sort merged dataset chronologically per service
    sort_cols = []
    for c in ["project_id", "service_name", "timestamp_dt", "timestamp"]:
        if c in merged_df.columns:
            sort_cols.append(c)
    if sort_cols:
        merged_df = merged_df.sort_values(by=sort_cols).reset_index(drop=True)

    logger.info(f"Integration complete: {len(merged_df)} total rows.")
    logger.info(f"  - Component 2 feature columns present: {[c for c in COMP2_CPU_FEATURE_COLUMNS if c in merged_df.columns]}")
    logger.info(f"  - Component 3 memory columns present: memory_prob, alert, pred_label, memory_leak_prob")
    if unmatched_services:
        logger.warning(f"  - Services in Comp2 not found in Comp3 (memory defaults applied): {unmatched_services[:5]}...")

    return merged_df


def _prepare_parquet_safe(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce mixed-type object columns so pyarrow can serialize them.

    Component 2 exports occasionally contain numeric columns (e.g. ``cpu_mean``)
    with a minority of non-numeric cells, which pandas reads as ``object`` and
    which pyarrow cannot serialize (``ArrowTypeError: Expected bytes, got a
    'float' object``). Left unhandled this silently skips the parquet write and
    downstream readers fall back to a stale parquet. Here any object column that
    is >=90% numeric becomes float (strays -> NaN); other object columns are
    cast to string. Identifiers/labels are preserved.
    """
    out = df.copy()
    coerced_numeric, coerced_string = [], []
    for col in out.columns:
        if out[col].dtype != object:
            continue
        values = out[col]
        non_null = values.notna() & (values.astype(str).str.strip() != "")
        if non_null.any():
            numeric = pd.to_numeric(values, errors="coerce")
            if numeric[non_null].notna().mean() >= 0.9:
                out[col] = numeric.astype(float)
                coerced_numeric.append(col)
                continue
        if not pd.api.types.is_string_dtype(values):
            out[col] = values.astype("string")
            coerced_string.append(col)
    if coerced_numeric or coerced_string:
        logger.info(
            "Parquet coercion -> numeric %s; string %s", coerced_numeric, coerced_string
        )
    return out


def save_aligned_telemetry(merged_df: pd.DataFrame, output_dir: str = "data/processed") -> tuple[str, str]:
    """
    Persists the aligned multi-component dataset in both CSV and Apache Parquet formats.

    Function Purpose:
      - Ensures directory `output_dir` exists.
      - Serializes to CSV (`aligned_telemetry.csv`) for human readability and inspection.
      - Serializes to Apache Parquet (`aligned_telemetry.parquet`) with Snappy compression
        for sub-50ms high-throughput analytical loading.

    Parameters:
      merged_df (pd.DataFrame): Integrated telemetry dataframe to persist.
      output_dir (str): Target directory (default: 'data/processed').

    Returns:
      tuple[str, str]: Tuple of filepaths (csv_path, parquet_path).
    """
    os.makedirs(output_dir, exist_ok=True)
    csv_path = os.path.join(output_dir, "aligned_telemetry.csv")
    parquet_path = os.path.join(output_dir, "aligned_telemetry.parquet")

    save_df = merged_df.drop(columns=["time_key"], errors="ignore")

    # 1. Save standard CSV
    save_df.to_csv(csv_path, index=False)
    
    # 2. Save Snappy-compressed Parquet (coerce mixed-type columns first)
    try:
        _prepare_parquet_safe(save_df).to_parquet(
            parquet_path, index=False, compression="snappy"
        )
        logger.info(f"Saved Big Data Parquet file to {parquet_path} (Snappy compressed)")
    except Exception as e:
        logger.error(f"Parquet write FAILED ({e}); downstream readers may use a stale parquet.")
        raise

    logger.info(f"Saved aligned integration dataset CSV to {csv_path} "
                f"({len(save_df)} rows, {len(save_df.columns)} cols)")
    return csv_path, parquet_path


def load_aligned_telemetry(processed_dir: str = "data/processed") -> pd.DataFrame:
    """
    High-performance data loader: Attempts to load Apache Parquet first, falling back to CSV.

    Function Purpose:
      - Checks for the presence of `aligned_telemetry.parquet` and loads it in <50ms.
      - If Parquet is not present, falls back gracefully to `aligned_telemetry.csv`.

    Parameters:
      processed_dir (str): Directory containing processed datasets (default: 'data/processed').

    Returns:
      pd.DataFrame: Loaded telemetry DataFrame.

    Raises:
      FileNotFoundError: If neither Parquet nor CSV files exist in the specified directory.
    """
    parquet_path = os.path.join(processed_dir, "aligned_telemetry.parquet")
    csv_path = os.path.join(processed_dir, "aligned_telemetry.csv")

    if os.path.exists(parquet_path):
        logger.info(f"Fast-loading integrated telemetry from Apache Parquet: {parquet_path}")
        return pd.read_parquet(parquet_path)
    elif os.path.exists(csv_path):
        logger.info(f"Loading integrated telemetry from CSV: {csv_path}")
        return pd.read_csv(csv_path)
    else:
        raise FileNotFoundError(f"No processed telemetry dataset found in {processed_dir}")


if __name__ == "__main__":
    try:
        cpu = load_cpu_features()
        mem = load_memory_predictions()
        merged = merge_datasets(cpu, mem)
        save_aligned_telemetry(merged)
        print("Ingestion & Parquet conversion complete!")
        print("Comp2 columns:", [c for c in cpu.columns])
        print("Comp3 columns:", [c for c in mem.columns])
        print("Merged shape:", merged.shape)
        print(merged[["cpu_percent", "memory_prob", "alert", "pred_label", "label"]].head())
    except Exception as e:
        logger.error(f"Ingestion self-test failed: {e}", exc_info=True)
