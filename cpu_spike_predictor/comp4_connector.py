"""
comp4_connector.py  — Drop-in connector for Component 2 and Component 3 teams
===========================================================================

HOW TO USE:
-----------
Component 2 team (CPU/Queue/System data owner):
    from comp4_connector import send_comp2_cpu_data
    send_comp2_cpu_data(service_name="srv-payment-backend", project_id="Proj_01",
                         cpu_percent=87.5, cpu_velocity=5.2, cpu_trend_5min=12.3,
                         cpu_trend_10min=20.1, in_flight_queue=150.0, incoming_rate=250.0,
                         processing_rate=230.0, queue_growth_rate=20.0, overload_flag=0,
                         queue_pressure_index=3.0)

Component 3 team (Memory data owner):
    from comp4_connector import send_comp3_memory_data
    send_comp3_memory_data(service_name="srv-payment-backend", project_id="Proj_01",
                            memory_prob=0.95, alert="TRUE", pred_label="FAILURE")

Combined send (if aggregator sends both):
    from comp4_connector import send_to_component4
"""

import requests
import json
from datetime import datetime

# API endpoint URLs for single-service and batch inference
COMPONENT4_API_URL = "http://localhost:8000/predict"
BATCH_API_URL      = "http://localhost:8000/batch_predict"


def send_to_component4(
    service_name: str,
    project_id: str = "Proj_01",
    cpu_percent: float = 0.0,
    cpu_velocity: float = 0.0,
    cpu_trend_5min: float = 0.0,
    cpu_trend_10min: float = 0.0,
    in_flight_queue: float = 0.0,
    incoming_rate: float = 0.0,
    processing_rate: float = 0.0,
    queue_growth_rate: float = 0.0,
    overload_flag: int = 0,
    queue_pressure_index: float = 0.0,
    memory_prob: float = 0.0,
    memory_alert: str = "FALSE",
    memory_pred_label: str = "NORMAL",
    timeout_sec: int = 5
) -> dict:
    """
    Sends combined Component 2 (CPU/Queue) and Component 3 (Memory) telemetry
    to Component 4's /predict REST API endpoint for real-time failure prediction.

    Function Purpose:
      - Packages telemetry from both subsystems into Component 4's standardized JSON schema.
      - Dispatches an HTTP POST request to the local or remote FastAPI prediction service.
      - Parses the predictive response (failure probabilities, RCA narrative, recommended SRE actions).
      - Handles network connectivity issues, timeouts, and unexpected HTTP errors gracefully.

    Parameters:
      service_name (str): The identifier of the microservice (e.g. 'srv-payment-backend').
      project_id (str): The project or environment group identifier (e.g. 'Proj_01').
      cpu_percent (float): Current CPU utilization percentage (0.0 to 100.0).
      cpu_velocity (float): Rate of change in CPU utilization over time.
      cpu_trend_5min (float): 5-minute rolling trend of CPU usage.
      cpu_trend_10min (float): 10-minute rolling trend of CPU usage.
      in_flight_queue (float): Number of pending requests currently queued.
      incoming_rate (float): Arrival rate of new incoming requests (req/sec).
      processing_rate (float): Service throughput / completion rate (req/sec).
      queue_growth_rate (float): Rate at which queue depth is expanding.
      overload_flag (int): Binary flag indicating whether the system is in overload (0 or 1).
      queue_pressure_index (float): Computed ratio/index representing queue congestion pressure.
      memory_prob (float): Memory leak probability score from Component 3 (0.0 to 1.0).
      memory_alert (str): Memory alert indicator flag ("TRUE" or "FALSE").
      memory_pred_label (str): Classification label from Component 3 ("NORMAL", "WARNING", "FAILURE").
      timeout_sec (int): Request timeout in seconds (default: 5).

    Returns:
      dict: The JSON response parsed from Component 4 API containing prediction results,
            or an empty dictionary {} if a connection failure or timeout occurs.
    """
    # 1. Construct the payload dictionary conforming to Component 4's TelemetryPayload Pydantic schema
    payload = {
        "service_name": service_name,
        "project_id": project_id,
        "comp2_cpu": {
            "cpu_percent": cpu_percent,
            "cpu_velocity": cpu_velocity,
            "cpu_trend_5min": cpu_trend_5min,
            "cpu_trend_10min": cpu_trend_10min,
            "in_flight_queue": in_flight_queue,
            "incoming_rate": incoming_rate,
            "processing_rate": processing_rate,
            "queue_growth_rate": queue_growth_rate,
            "overload_flag": overload_flag,
            "queue_pressure_index": queue_pressure_index,
        },
        "comp3_memory": {
            "memory_prob": memory_prob,
            "alert": memory_alert,
            "pred_label": memory_pred_label,
        },
    }
    try:
        # 2. Transmit the telemetry payload via HTTP POST to the /predict endpoint
        response = requests.post(COMPONENT4_API_URL, json=payload, timeout=timeout_sec)
        # Raise an exception if an HTTP 4xx or 5xx status error is returned
        response.raise_for_status()
        result = response.json()

        # 3. Extract key diagnostic metrics for immediate console feedback
        action = result.get("action_recommended", "UNKNOWN")
        prob = result.get("cpu_failure_prob", 0) * 100
        mem_p = result.get("memory_prob", 0) * 100
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {service_name:<30} "
              f"CPU_prob={prob:5.1f}%  Mem_prob={mem_p:5.1f}%  → {action}")
        return result
    except requests.exceptions.ConnectionError:
        # Occurs if the FastAPI uvicorn server is offline or unreachable
        print(f"[ERROR] Cannot connect to Component 4 API at {COMPONENT4_API_URL}")
        print("        Make sure the API is running:  uvicorn src.api:app --port 8000")
        return {}
    except requests.exceptions.Timeout:
        # Occurs when the API takes longer than timeout_sec to respond
        print(f"[ERROR] Component 4 API timed out after {timeout_sec}s for {service_name}")
        return {}
    except Exception as e:
        # Catch-all for other unexpected transport or JSON parsing exceptions
        print(f"[ERROR] Unexpected error calling Component 4 API: {e}")
        return {}


def send_comp2_cpu_data(
    service_name: str,
    project_id: str = "Proj_01",
    cpu_percent: float = 0.0,
    cpu_velocity: float = 0.0,
    cpu_trend_5min: float = 0.0,
    cpu_trend_10min: float = 0.0,
    in_flight_queue: float = 0.0,
    incoming_rate: float = 0.0,
    processing_rate: float = 0.0,
    queue_growth_rate: float = 0.0,
    overload_flag: int = 0,
    queue_pressure_index: float = 0.0,
    timeout_sec: int = 5,
) -> dict:
    """
    Convenience wrapper for the Component 2 team to submit CPU, queue, and system telemetry.

    Function Purpose:
      - Allows the CPU Spike Analyzer (Component 2) to send its 10 core metrics without needing
        to specify Component 3 memory fields.
      - Component 3 memory values automatically default to normal/healthy baseline values
        (memory_prob=0.0, alert="FALSE", pred_label="NORMAL").

    Parameters:
      service_name (str): Microservice identifier.
      project_id (str): Associated project or environment group.
      cpu_percent (float): Current CPU usage percentage.
      cpu_velocity (float): First derivative / rate of CPU change.
      cpu_trend_5min (float): 5-minute rolling delta in CPU utilization.
      cpu_trend_10min (float): 10-minute rolling delta in CPU utilization.
      in_flight_queue (float): Number of unserviced messages/requests in the backlog.
      incoming_rate (float): Input request arrival throughput.
      processing_rate (float): Server request processing throughput.
      queue_growth_rate (float): Derivative of queue backlog growth.
      overload_flag (int): Saturation/overload condition indicator (0 or 1).
      queue_pressure_index (float): Measure of queuing bottleneck pressure.
      timeout_sec (int): Request timeout in seconds.

    Returns:
      dict: Component 4 prediction response.
    """
    # Delegate to send_to_component4 with memory parameters defaulted to healthy/unaffected
    return send_to_component4(
        service_name=service_name, project_id=project_id,
        cpu_percent=cpu_percent, cpu_velocity=cpu_velocity,
        cpu_trend_5min=cpu_trend_5min, cpu_trend_10min=cpu_trend_10min,
        in_flight_queue=in_flight_queue, incoming_rate=incoming_rate,
        processing_rate=processing_rate, queue_growth_rate=queue_growth_rate,
        overload_flag=overload_flag, queue_pressure_index=queue_pressure_index,
        timeout_sec=timeout_sec,
    )


def send_comp3_memory_data(
    service_name: str,
    project_id: str = "Proj_01",
    memory_prob: float = 0.0,
    alert: str = "FALSE",
    pred_label: str = "NORMAL",
    timeout_sec: int = 5,
) -> dict:
    """
    Convenience wrapper for the Component 3 (MUP) team to submit memory leak predictions.

    Function Purpose:
      - Allows the Memory Usage Predictor team to send memory failure predictions independently.
      - Component 2 CPU metrics default to 0.0, signaling to Component 4 that this call is
        a memory-only telemetry update.

    Parameters:
      service_name (str): Microservice identifier.
      project_id (str): Project or environment group identifier.
      memory_prob (float): Model predicted memory leak probability (0.0 to 1.0).
      alert (str): Memory alarm flag ("TRUE" or "FALSE").
      pred_label (str): Classification outcome ("NORMAL", "WARNING", "FAILURE").
      timeout_sec (int): Request timeout in seconds.

    Returns:
      dict: Component 4 prediction response.
    """
    # Delegate to send_to_component4 with CPU parameters defaulted to zero
    return send_to_component4(
        service_name=service_name, project_id=project_id,
        memory_prob=memory_prob, memory_alert=alert, memory_pred_label=pred_label,
        timeout_sec=timeout_sec,
    )


def send_batch_to_component4(services: list[dict], timeout_sec: int = 10) -> list[dict]:
    """
    Transmits a batch of telemetry payloads across multiple microservices simultaneously.

    Function Purpose:
      - Reduces network overhead by sending multiple service records in a single HTTP request
        to the /batch_predict endpoint.
      - Normalizes field keys across both Component 2 and Component 3 formats.
      - Prints per-service summaries and returns the collection of inference outputs.

    Parameters:
      services (list[dict]): A list of dictionaries, where each dictionary contains telemetry
                             fields for one microservice (matching send_to_component4 parameters).
      timeout_sec (int): Request timeout in seconds (default: 10).

    Returns:
      list[dict]: List of prediction response dictionaries, one per input microservice.
    """
    try:
        payloads = []
        # 1. Iterate over each service entry and structure CPU and memory blocks
        for s in services:
            cpu_fields = {
                "cpu_percent": s.get("cpu_percent", 0.0),
                "cpu_velocity": s.get("cpu_velocity", 0.0),
                "cpu_trend_5min": s.get("cpu_trend_5min", 0.0),
                "cpu_trend_10min": s.get("cpu_trend_10min", 0.0),
                "in_flight_queue": s.get("in_flight_queue", 0.0),
                "incoming_rate": s.get("incoming_rate", 0.0),
                "processing_rate": s.get("processing_rate", 0.0),
                "queue_growth_rate": s.get("queue_growth_rate", 0.0),
                "overload_flag": s.get("overload_flag", 0),
                "queue_pressure_index": s.get("queue_pressure_index", 0.0),
            }
            mem_fields = {
                "memory_prob": s.get("memory_prob", 0.0),
                "alert": s.get("memory_alert", s.get("alert", "FALSE")),
                "pred_label": s.get("memory_pred_label", s.get("pred_label", "NORMAL")),
            }
            payloads.append({
                "service_name": s["service_name"],
                "project_id": s.get("project_id", "Proj_01"),
                "comp2_cpu": cpu_fields,
                "comp3_memory": mem_fields,
            })

        # 2. Dispatch batch POST request to Component 4's /batch_predict endpoint
        response = requests.post(BATCH_API_URL, json={"services": payloads}, timeout=timeout_sec)
        response.raise_for_status()
        results = response.json()

        # 3. Log high-level prediction summary for each service in the batch
        for r in results:
            action = r.get("action_recommended", "UNKNOWN")
            prob = r.get("cpu_failure_prob", 0) * 100
            name = r.get("service_name", "?")
            print(f"[{datetime.now().strftime('%H:%M:%S')}] {name:<30} CPU_prob={prob:5.1f}%  → {action}")
        return results
    except requests.exceptions.ConnectionError:
        print(f"[ERROR] Cannot connect to Component 4 API at {BATCH_API_URL}")
        return []
    except Exception as e:
        print(f"[ERROR] Batch call failed: {e}")
        return []


if __name__ == "__main__":
    # Self-test routine: Sends a synthetic telemetry record to test API connectivity
    print("Testing connection to Component 4 API...\n")
    result = send_to_component4(
        service_name="test-service",
        project_id="Proj_01",
        cpu_percent=50.0, cpu_velocity=2.0, cpu_trend_5min=3.0, cpu_trend_10min=5.0,
        in_flight_queue=80.0, incoming_rate=200.0, processing_rate=195.0,
        queue_growth_rate=5.0, overload_flag=0, queue_pressure_index=0.4,
        memory_prob=0.2, memory_alert="FALSE", memory_pred_label="NORMAL",
    )
    if result:
        print("\nConnection successful! Full API response:")
        print(json.dumps(result, indent=2))
    else:
        print("\nConnection failed. Is the API running?")
        print("  Run:  uvicorn src.api:app --host 0.0.0.0 --port 8000")
