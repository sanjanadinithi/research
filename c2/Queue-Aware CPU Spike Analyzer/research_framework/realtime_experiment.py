import asyncio
import aiohttp
from aiohttp import web
import aiohttp_cors
import time
import json
import logging
from collections import deque
import numpy as np
import csv
import os
import sys
import tempfile
import random
import uuid
import math
import re

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# Import single authoritative QPI function from queue_analyzer to enforce 100% mathematical consistency
from queue_analyzer import calculate_qpi

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(message)s')

NORMAL_RATE    = 5
SPIKE_DURATION = 180
SPIKE_INTERVAL = 120
CSV_FILE       = os.path.join(SCRIPT_DIR, "final_research_dataset.csv")
CONFIG_FILE    = os.path.join(SCRIPT_DIR, "services_config.json")
CSV_CLEANUP_INTERVAL = 1800  # Reset CSV dataset every 30 minutes to prevent storage bloat in production

from urllib.parse import urlparse

def validate_service_url(url):
    """
    Validates URL structure:
    - Must be string, < 2048 chars
    - Scheme must be http or https
    - Hostname must be non-empty
    """
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        return False, "URL must be a non-empty string under 2048 characters."
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        return False, "URL scheme must be http or https."
    if not parsed.netloc or not parsed.hostname:
        return False, "URL must contain a valid hostname."
    return True, ""

def load_services():
    """Reads services from services_config.json, standardizing schema."""
    services = []
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                cfg = json.load(f)
                raw_services = cfg.get("services", [])
                for s in raw_services:
                    svc_id = s.get("id") or s.get("name")
                    platform = s.get("platform")
                    if not platform:
                        name_lower = (s.get("name") or "").lower()
                        if "azure" in name_lower: platform = "azure"
                        elif "render" in name_lower: platform = "render"
                        elif "oracle" in name_lower: platform = "oracle"
                        else: platform = "other"
                    
                    services.append({
                        "id": svc_id,
                        "name": s.get("name", svc_id),
                        "base_url": s.get("base_url", "").strip().rstrip("/"),
                        "platform": platform,
                        "enabled": bool(s.get("enabled", True)),
                        "status": s.get("status", "unknown"),
                        "last_checked": s.get("last_checked", None)
                    })
        except Exception as e:
            logging.error(f"[Registry] Error loading {CONFIG_FILE}: {e}")
    return services

def save_services(services_list):
    """Saves services list to services_config.json safely."""
    try:
        data = {
            "_comment": "Multi-Cloud microservices config for Azure, Render, and Oracle Cloud endpoints",
            "services": services_list
        }
        with open(CONFIG_FILE, 'w') as f:
            json.dump(data, f, indent=2)
        return True
    except Exception as e:
        logging.error(f"[Registry] Error saving {CONFIG_FILE}: {e}")
        return False

def get_services():
    return load_services()

def get_enabled_services():
    """Returns a dict of {name: base_url} for enabled services in services_config.json."""
    services = load_services()
    result = {}
    for s in services:
        if s.get("enabled", True) and s.get("base_url", "").startswith("http"):
            result[s["name"]] = s["base_url"]
    return result

def infer_region(base_url, platform):
    """Best-effort region extraction from the service URL."""
    try:
        host = urlparse(base_url).netloc
        parts = host.split(".")
        if "azurecontainerapps.io" in host and len(parts) >= 4:
            return parts[-3]
        if "onrender.com" in host:
            return "render"
        if re.match(r"^\d+\.\d+\.\d+\.\d+(:\d+)?$", host):
            return "oracle-vm"
    except Exception:
        pass
    return platform or "unknown"

def derive_workload_level(inc_rate):
    """Coarse workload tier derived from observed request arrival rate."""
    if inc_rate <= 15:
        return "low"
    if inc_rate <= 60:
        return "medium"
    if inc_rate <= 150:
        return "high"
    return "very_high"

async def check_service_connectivity(session, base_url):
    """Determines service connectivity state without blocking registration."""
    base_url = (base_url or "").strip().rstrip("/")
    try:
        async with session.get(f"{base_url}/health", timeout=aiohttp.ClientTimeout(total=3.0)) as resp:
            if resp.status == 200:
                return "healthy"
            elif resp.status != 404:
                return "health_check_failed"
    except Exception:
        pass

    try:
        async with session.get(f"{base_url}/ping", timeout=aiohttp.ClientTimeout(total=3.0)) as resp:
            if resp.status == 200:
                return "reachable"
            return "unreachable"
    except asyncio.TimeoutError:
        return "timeout"
    except Exception:
        return "unreachable"

def add_service(service_data):
    services = load_services()
    svc_id = service_data.get("id") or service_data.get("name")
    if not svc_id:
        return False, "Service name/id is required.", None
        
    for s in services:
        if s["id"] == svc_id or s["name"] == service_data.get("name"):
            return False, f"Service with ID/name '{svc_id}' already exists.", None

    is_valid, msg = validate_service_url(service_data.get("base_url", ""))
    if not is_valid:
        return False, msg, None

    new_svc = {
        "id": svc_id,
        "name": service_data.get("name", svc_id),
        "base_url": service_data.get("base_url", "").strip().rstrip("/"),
        "platform": service_data.get("platform", "other").lower(),
        "enabled": bool(service_data.get("enabled", True)),
        "status": service_data.get("status", "unknown"),
        "last_checked": service_data.get("last_checked", None)
    }
    services.append(new_svc)
    save_services(services)
    return True, "Service registered successfully.", new_svc

def update_service(service_id, service_data):
    services = load_services()
    target_idx = None
    for idx, s in enumerate(services):
        if s["id"] == service_id or s["name"] == service_id:
            target_idx = idx
            break

    if target_idx is None:
        return False, f"Service '{service_id}' not found.", None

    if "base_url" in service_data:
        is_valid, msg = validate_service_url(service_data["base_url"])
        if not is_valid:
            return False, msg, None

    svc = services[target_idx]
    if "name" in service_data:
        svc["name"] = service_data["name"]
    if "base_url" in service_data:
        svc["base_url"] = service_data["base_url"].strip().rstrip("/")
    if "platform" in service_data:
        svc["platform"] = service_data["platform"].lower()
    if "enabled" in service_data:
        svc["enabled"] = bool(service_data["enabled"])
    if "status" in service_data:
        svc["status"] = service_data["status"]

    services[target_idx] = svc
    save_services(services)
    return True, "Service updated successfully.", svc

def delete_service(service_id):
    services = load_services()
    filtered = [s for s in services if s["id"] != service_id and s["name"] != service_id]
    if len(filtered) == len(services):
        return False, f"Service '{service_id}' not found."
    save_services(filtered)
    return True, "Service deleted successfully."

REGISTERED_SERVICES = get_enabled_services()
stats = {"in_flight": 0, "total_sent": 0, "total_completed": 0, "errors": 0}
running_service_names = []
current_metrics = None
discovered_ports = {}
global_container_list = []
global_container_stats = {}
incident_service = "None"
patient_zero = "None"
spike_active = False

MIN_BASELINE_SAMPLES  = 60   # minimum to enter PROVISIONAL tier
FULL_BASELINE_SAMPLES = 300  # required for full statistical classification
healthy_cpu_history   = {}
healthy_queue_history = {}
healthy_qpi_history   = {}
service_states        = {}   # {name: {state, abnormal_count, abnormal_start}}
incident_phase_history = {}
baseline_ready = asyncio.Event()

# Per-service rolling trackers for derived metrics
all_cpu_history           = {}   # every CPU reading (not filtered by HEALTHY) for trend windows
last_cpu_per_service      = {}   # previous cpu value -> velocity
last_vel_per_service      = {}   # previous velocity -> acceleration
last_accel_per_service    = {}   # previous acceleration
last_q_per_service        = {}   # previous queue depth -> growth rate
last_q_growth_per_service = {}   # previous queue growth rate
last_ts_per_service       = {}   # previous timestamp
obs_count_per_service     = {}   # observation count per service
spike_start_time          = None # wall-clock time when spike_active last flipped to True
frozen_qref               = {}   # calibrated Qref snapshot per service; never updated by live data

# --- Request-counter semantics & queue data-quality trackers ---
# Live fleets are heterogeneous: some agents emit cumulative (monotonic)
# request totals, others (sidecar/sidecar.py) emit per-second windowed counts.
# Deltas of windowed counts are meaningless, so each counter's style is
# classified per service from recent raw history (see classify_counter).
COUNTER_CLASSIFY_WINDOW = 30   # raw counter samples examined for classification
QUEUE_STALE_WINDOW      = 30   # identical non-zero queue ticks before flagging stale (flags before 60s calibration ends)
RATE_AVG_WINDOW         = 90.0 # seconds of counter history averaged for cumulative rates
MIN_RATE_SPAN           = 5.0  # min seconds of same-epoch history before a rate is reported
raw_counter_history = {}  # {name: {"inc": deque, "proc": deque}} of raw counter values
counter_mode        = {}  # {name: {"inc": "cumulative"|"windowed"|"unknown", "proc": ...}}
rate_windows        = {}  # {name: {"inc": deque((ts, val)), "proc": ...}} for window-averaged rates
queue_raw_history   = {}  # {name: deque of raw queue readings}
queue_stale         = {}  # {name: bool} -- True while queue is a stuck placeholder
queue_stale_logged  = {}  # {name: bool} -- warn-once latch per stuck episode

# Per-service real platform failure signal trackers (reset each telemetry tick)
# These capture OBSERVED events from the live services, not manufactured thresholds
per_service_http_errors   = {}   # {service_name: int}  -- count of non-200 /ping responses in last window
per_service_timeouts      = {}   # {service_name: int}  -- count of connection timeouts in last window
per_service_requests_sent = {}   # {service_name: int}  -- total /ping requests sent in last window
# Live-detected build stacks from /metrics payloads (icon use only, never telemetry)
service_stacks            = {}   # {service_name: "node"|"python"|"go"|"java"|"ruby"|"php"|"rust"|"dotnet"|"other"}
# Platform-level health signals polled from /metrics and /health (updated by stats_polling_task)
global_platform_signals   = {}   # {service_name: {"service_unreachable": 0/1, "health_check_failed": 0/1}}

async def discovery_task(session):
    global global_container_list, discovered_ports, running_service_names
    logging.info("Discovery Task Started (Dynamic Microservice Health Checker)")
    while True:
        try:
            current_config = get_enabled_services()
            for name, base_url in current_config.items():
                discovered_ports[name] = base_url
                if name not in global_container_list:
                    global_container_list.append(name)

            # Clean up services that were deleted or disabled in services_config.json
            active_names = list(current_config.keys())
            for name in list(discovered_ports.keys()):
                if name not in active_names:
                    discovered_ports.pop(name, None)
                    if name in global_container_list:
                        global_container_list.remove(name)

            running_service_names = list(discovered_ports.keys())
        except Exception as e:
            logging.error(f"Discovery Task Exception: {e}")
        await asyncio.sleep(10)


# PROJECT-LEVEL TELEMETRY FILTER
# Each cloud microservice may return extra fields (memory_usage_mb, threads,
# goroutines, pid, ruby_version, memory_utilization_percent, etc.).
# Only the fields listed in PROJECT_FIELD_MAP are kept — everything else is
# dropped so the CSV stays consistent with the canonical research schema.

PROJECT_FIELD_MAP = [
    # (raw key(s) accepted from /metrics, internal field name, type)
    (("cpu_usage_percent", "cpu_percent"), "cpu", float),
    (("incoming_requests",),               "incoming", int),
    (("processing_requests",),             "processing", int),
    (("queue_length",),                    "queue", int),
    (("latency_ms", "response_time_ms"),   "latency_ms", float),
]

def filter_project_telemetry(data):
    """Keep only fields this project needs; drop service-specific extras."""
    out = {}
    cpu_metric_present = False
    for raw_keys, internal, caster in PROJECT_FIELD_MAP:
        value = None
        for k in raw_keys:
            if k in data and data[k] is not None:
                value = data[k]
                break
        if internal == "cpu" and value is not None:
            cpu_metric_present = True
        if value is None:
            value = 0.0 if caster is float else 0
        try:
            out[internal] = caster(value)
        except (ValueError, TypeError):
            out[internal] = 0.0 if caster is float else 0
            if internal == "cpu":
                cpu_metric_present = False
    out["cpu"] = min(float(out["cpu"]), 100.0)
    out["cpu_metric_present"] = int(cpu_metric_present)
    return out

def migrate_csv_schema(csv_path, fieldnames):
    """Atomically migrate a CSV header in place without creating an archive CSV."""
    fieldnames = list(fieldnames)
    directory = os.path.dirname(os.path.abspath(csv_path))
    fd, temp_path = tempfile.mkstemp(prefix=".dataset_schema_", suffix=".tmp", dir=directory)
    os.close(fd)
    try:
        with open(csv_path, newline="", encoding="utf-8-sig", errors="replace") as source:
            reader = csv.DictReader(source)
            with open(temp_path, "w", newline="", encoding="utf-8") as target:
                writer = csv.DictWriter(target, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                for row in reader:
                    writer.writerow({name: row.get(name, "") or "" for name in fieldnames})
        os.replace(temp_path, csv_path)
    except Exception:
        if os.path.exists(temp_path):
            os.remove(temp_path)
        raise

# --- Build-stack signatures for live runtime detection ---------------------
# Substring tokens matched (lowercased) against the raw /metrics payload
# (keys + string values). Only drives the UI stack icon — never telemetry.
# Order matters: Node tokens are checked before Java ("javascript" contains
# "java"), and Go uses multi-char tokens ("gin" alone matches "login").
STACK_SIGNATURES = [
    ("node",   ("nodejs", "node.js", "npm", "express", "fastify", "nestjs", "pm2")),
    ("python", ("python", "pip", "django", "flask", "fastapi", "uvicorn", "gunicorn")),
    ("go",     ("golang", "goroutine", "go_memstats", "go_gc_", "gin-gonic")),
    ("java",   ("jvm", "spring", "quarkus", "micronaut", "tomcat", "micrometer")),
    ("ruby",   ("ruby", "rails", "puma", "sidekiq")),
    ("php",    ("php", "composer", "laravel", "symfony", "opcache")),
    ("rust",   ("rustc", "cargo", "tokio", "actix")),
    ("dotnet", ("dotnet", "aspnet", "kestrel", "microsoft")),
]

def detect_stack(payload):
    """Best-effort build-stack guess from a raw /metrics payload; 'other' if unknown."""
    blobs = []
    def walk(o, depth=0):
        if depth > 3 or len(blobs) > 200:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                blobs.append(str(k))
                walk(v, depth + 1)
        elif isinstance(o, (list, tuple)):
            for v in list(o)[:50]:
                walk(v, depth + 1)
        elif isinstance(o, str):
            blobs.append(o)
    try:
        walk(payload)
    except Exception:
        return "other"
    text = " ".join(blobs).lower()
    for stack, tokens in STACK_SIGNATURES:
        if any(t in text for t in tokens):
            return stack
    return "other"

def classify_counter(history):
    """Decide whether a remote request counter is cumulative (monotonic total)
    or windowed (per-second count, as emitted by sidecar/sidecar.py).

    Cumulative counters only ever decrease on service restart (rare); windowed
    counts jitter up AND down between consecutive polls. Returns "cumulative",
    "windowed", or "unknown" when there are too few samples to tell.
    """
    vals = list(history)
    if len(vals) < 5:
        return "unknown"
    steps = len(vals) - 1
    decreases = sum(1 for a, b in zip(vals, vals[1:]) if b < a)
    if decreases / steps > 0.25:
        return "windowed"
    return "cumulative"

def long_window_rate(name, kind, curr, now):
    """Mean request rate over RATE_AVG_WINDOW for cumulative counters.

    Per-tick deltas are degenerate when stat sweeps land in multi-second
    bursts (live fleets polled sequentially with timeouts): ~93% of ticks read
    0.0 with absurd single-tick spikes (16x-50x the true rate) when a sweep
    lands, because a multi-second accumulation gets divided by a ~1s dt.
    Averaging over the window reports a steady, truthful rate instead.
    Counter resets (redeploy/restart) are handled by dropping pre-reset
    samples; until MIN_RATE_SPAN of same-epoch history exists, rate is 0.0.
    """
    curr = max(0, curr)
    w = rate_windows.setdefault(name, {"inc": deque(), "proc": deque()})[kind]
    w.append((now, curr))
    # Same-epoch only: drop leading samples from before a counter reset.
    while len(w) > 1 and w[0][1] > curr:
        w.popleft()
    # Bound to the averaging window (always keep the newest 2 samples).
    while len(w) > 2 and now - w[0][0] > RATE_AVG_WINDOW:
        w.popleft()
    if len(w) < 2:
        return 0.0
    old_ts, old_val = w[0]
    span = now - old_ts
    if span < MIN_RATE_SPAN:
        return 0.0
    return max(0.0, (curr - old_val) / span)

def update_queue_staleness(name, q_len):
    """Flag placeholder queue telemetry.

    A non-zero queue frozen bit-identical for QUEUE_STALE_WINDOW consecutive
    ticks is an agent-side constant, not a measurement (a real queue breathes,
    and a truly idle service reports 0, not 1). Returns True while stale.
    QPI itself is left untouched for research continuity; consumers filter on
    the queue_stale column instead.
    """
    hist = queue_raw_history.setdefault(name, deque(maxlen=QUEUE_STALE_WINDOW))
    hist.append(float(q_len))
    if len(hist) < QUEUE_STALE_WINDOW:
        queue_stale[name] = False
        return False
    first = hist[0]
    stale = first != 0 and all(v == first for v in hist)
    queue_stale[name] = stale
    if stale and not queue_stale_logged.get(name):
        queue_stale_logged[name] = True
        logging.warning(
            f"[DATA QUALITY] {name}: queue_length stuck at {first:g} for "
            f"{QUEUE_STALE_WINDOW}s — flagging queue_stale=1; QPI queue term unreliable."
        )
    elif not stale:
        queue_stale_logged[name] = False  # re-arm if the queue unsticks
    return stale

def queue_signals_ok(q_stale):
    """Whether queue-derived signals may drive verdicts and baselines.

    Queue z-scores, QPI, and the dynamic queue/QPI thresholds are only
    meaningful when the queue itself is a measurement. A stale queue is an
    agent-side placeholder constant — and any baseline learned from it
    describes the placeholder, not the service (observed live: stale Q=Qref=1
    with balanced flow pins QPI at exactly 1.0, i.e. a 23-sigma "failure" on
    healthy services). CPU and real platform signals stay fully active.
    """
    return not q_stale

def derive_observed_state(actual_failure, actual_degradation):
    """Classify observed platform outcomes independently of detector predictions."""
    if actual_failure:
        return "FAILED"
    if actual_degradation:
        return "DEGRADED"
    return "HEALTHY"

def combine_operational_state(detector_state, actual_failure):
    """Promote confirmed platform outages while retaining the detector verdict separately."""
    return "FAILED" if actual_failure else detector_state

def derive_incident_phase(baseline_tier, observed_state, fault_injected, previous_phase=None):
    """Label incident phases from observed outcomes/interventions, not predictions."""
    if observed_state == "FAILED":
        return "PEAK"
    if observed_state == "DEGRADED" or fault_injected:
        return "ONSET"
    if previous_phase in ("ONSET", "PEAK"):
        return "RECOVERY"
    if previous_phase == "RECOVERY":
        return "NORMAL"
    if baseline_tier == "CALIBRATING":
        return "CALIBRATING"
    return "NORMAL"

async def poll_health(session, base_url):
    """Poll /health endpoint and return (is_healthy: bool)."""
    base_url = (base_url or "").strip().rstrip("/")
    try:
        async with session.get(f"{base_url}/health", timeout=aiohttp.ClientTimeout(total=3.0)) as resp:
            if resp.status == 200:
                data = await resp.json(content_type=None)
                return bool(data.get("target_reachable", True))
            elif resp.status == 404:
                # /health route is not implemented on this container variant (e.g., Render direct services).
                # HTTP 404 (Route Not Found) is an endpoint configuration state, NOT a platform failure.
                return True
            return False  # HTTP 5xx / server errors = health check failed
    except Exception:
        return False  # timeout or connection refused = health check failed

async def stats_polling_task():
    """Poll each sidecar /metrics AND /health each cycle. Capture REAL platform signals."""
    global global_container_stats, global_platform_signals
    logging.info("Stats Task Started (Real Multi-Cloud Platform Signal Poller)")
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                new_stats   = {}
                new_signals = {}
                for name, base_url in list(discovered_ports.items()):
                    base_url = (base_url or "").strip().rstrip("/")
                    service_unreachable  = 0
                    health_check_failed  = 0
                    try:
                        async with session.get(
                            f"{base_url}/metrics",
                            timeout=aiohttp.ClientTimeout(total=4.0)
                        ) as resp:
                            if resp.status == 200:
                                data = await resp.json(content_type=None)
                                # FILTER: keep only project-relevant fields, discard extra keys
                                filtered = filter_project_telemetry(data)
                                try:
                                    service_stacks[name] = detect_stack(data)
                                except Exception:
                                    pass
                                new_stats[name] = {
                                    "cpu":        filtered["cpu"],
                                    "cpu_metric_present": filtered["cpu_metric_present"],
                                    "incoming":   filtered["incoming"],
                                    "processing": filtered["processing"],
                                    "queue":      filtered["queue"],
                                    "latency_ms": filtered["latency_ms"],
                                }
                            else:
                                # /metrics returned HTTP error (502, 503, 504 …) — REAL platform signal
                                service_unreachable = 1
                                logging.warning(f"[PLATFORM SIGNAL] {name}: /metrics returned HTTP {resp.status} → service_unreachable=1")
                                new_stats[name] = {"cpu": 0.0, "cpu_metric_present": 0, "incoming": 0, "processing": 0, "queue": 0, "latency_ms": 0.0}
                    except asyncio.TimeoutError:
                        # Connection to /metrics timed out — REAL platform signal
                        service_unreachable = 1
                        logging.warning(f"[PLATFORM SIGNAL] {name}: /metrics TIMEOUT → service_unreachable=1")
                        new_stats[name] = {"cpu": 0.0, "cpu_metric_present": 0, "incoming": 0, "processing": 0, "queue": 0, "latency_ms": 0.0}
                    except Exception:
                        service_unreachable = 1
                        logging.warning(f"[PLATFORM SIGNAL] {name}: /metrics CONNECTION REFUSED → service_unreachable=1")
                        new_stats[name] = {"cpu": 0.0, "cpu_metric_present": 0, "incoming": 0, "processing": 0, "queue": 0, "latency_ms": 0.0}

                    # Poll /health for target-reachability signal (separate from /metrics)
                    if not service_unreachable:
                        healthy = await poll_health(session, base_url)
                        health_check_failed = 0 if healthy else 1
                        if health_check_failed:
                            logging.warning(f"[PLATFORM SIGNAL] {name}: /health reports target_reachable=false → health_check_failed=1")

                    new_signals[name] = {
                        "service_unreachable": service_unreachable,
                        "health_check_failed": health_check_failed,
                    }

                if new_stats:
                    global_container_stats  = new_stats
                if new_signals:
                    global_platform_signals = new_signals
            except Exception as e:
                logging.error(f"stats_polling_task error: {e}")
            await asyncio.sleep(1)

async def fetch(session, url, service_name=None):
    """Send one /ping request. Track per-service HTTP errors and timeouts."""
    stats["in_flight"]  += 1
    stats["total_sent"] += 1
    if service_name:
        per_service_requests_sent[service_name] = per_service_requests_sent.get(service_name, 0) + 1
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=5.0)) as response:
            if response.status >= 400:
                stats["errors"] += 1
                if service_name:
                    per_service_http_errors[service_name] = per_service_http_errors.get(service_name, 0) + 1
                    if response.status >= 500:
                        logging.warning(f"[PLATFORM SIGNAL] {service_name}: /ping HTTP {response.status} → http_error")
            await response.text()
    except asyncio.TimeoutError:
        stats["errors"] += 1
        if service_name:
            per_service_timeouts[service_name]    = per_service_timeouts.get(service_name, 0) + 1
            per_service_http_errors[service_name] = per_service_http_errors.get(service_name, 0) + 1
        logging.warning(f"[PLATFORM SIGNAL] {service_name or url}: /ping TIMEOUT → request_timeout")
    except Exception:
        stats["errors"] += 1
        if service_name:
            per_service_http_errors[service_name] = per_service_http_errors.get(service_name, 0) + 1
    finally:
        stats["in_flight"]      -= 1
        stats["total_completed"] += 1

async def metrics_collector():
    global current_metrics, baseline_ready
    logging.info("Starting Advanced Dynamic Baseline Metrics Collector...")

    
    # CANONICAL RESEARCH DATASET SCHEMA 
    # Categorized into 10 explicit research layers 
    
    csv_keys = [
        # 1. IDENTIFICATION
        "timestamp", "time", "incident_id", "service",

        # 1b. DEPLOYMENT METADATA (cloud provider, region, instance info)
        "cloud_provider", "region", "instance_id", "instance_count",

        # 2. RAW TELEMETRY (Original observed measurements — NEVER overwritten)
        "cpu_percent", "in_flight_queue", "incoming_rate", "processing_rate", "latency_ms",
        "workload_level",

        # 3. NORMALIZED FEATURES (0-1 / Z-score scaled for ML compatibility)
        "cpu_percent_norm", "in_flight_queue_norm", "cpu_velocity_norm",

        # 4. QUEUE DYNAMICS (Consolidated: arrival_processing_diff = lambda - mu)
        "queue_growth_rate", "arrival_processing_diff", "processing_efficiency", "overload_flag",

        # 4b. DATA QUALITY & COUNTER SEMANTICS
        # queue_stale=1 while the agent reports a frozen non-zero placeholder;
        # *_counter_mode records how incoming/processing rates were derived
        # ("cumulative" window-averaged vs "windowed" direct read vs "unknown").
        "queue_stale", "cpu_metric_suspect", "incoming_counter_mode", "processing_counter_mode",

        # 5. TEMPORAL / DYNAMIC FEATURES (Current timestamp t features ONLY — NO future data)
        "cpu_velocity", "cpu_acceleration", "cpu_trend_5min", "cpu_trend_10min", "cpu_5min_avg",

        # 5b. TIME-AHEAD CPU FORECAST (linear extrapolation from cpu_velocity)
        "predicted_cpu_5min", "predicted_cpu_10min", "predicted_cpu_15min",

        # 6. QUEUE PRESSURE
        "qref", "qpi", "cpu_pressure_index", "overall_cpu_queue_pressure",

        # 7. STATISTICAL BASELINE METRICS
        "baseline_tier", "cpu_mean", "cpu_std", "cpu_p95", "cpu_p99", "cpu_zscore",
        "queue_mean", "queue_std", "queue_p95", "queue_p99", "queue_zscore",
        "qpi_mean", "qpi_std", "qpi_p95", "qpi_p99", "qpi_zscore",
        "abnormal_duration_seconds",

        # 8. EXPERIMENT METADATA ( ground truth — intervention)
        "fault_injected", "is_patient_zero", "failing_service", "patient_zero", "incident_duration",

        # 9a. REAL OBSERVED PLATFORM FAILURE SIGNALS (from /metrics, /health, /ping responses)
        #     These are the ground-truth failure events observed from Cloude.
        #     actual_failure is derived ONLY from these signals — NOT from CPU/queue thresholds.
        "service_unreachable", "health_check_failed", "request_timeout",
        "http_errors_per_sec", "error_rate",

        # 9b. SYSTEM OUTCOME (Heuristic detector and operational state are separate)
        "actual_degradation", "actual_failure", "observed_state", "detector_state", "predicted_state", "system_state", "workload_state", "incident_phase",

        # 9c. EXPLICIT OVERLOAD TARGET (CPU>=90% or observed platform failure)
        "overload",
    ]

    if not os.path.isfile(CSV_FILE) or os.path.getsize(CSV_FILE) == 0:
        with open(CSV_FILE, mode='w', newline='') as f:
            csv.DictWriter(f, fieldnames=csv_keys).writeheader()
# MAIN MONITORING LOOP 
    while True:
        start_loop = time.time()
        try:
            containers     = global_container_list
            container_stats = global_container_stats
            current_running = [c for c in containers if c in discovered_ports]

            global_predicted_state = "HEALTHY"
            global_highest_cpu     = 0.0
            epsilon                = 0.001
            all_calibrated         = bool(current_running)

            service_rows = []

            for name in current_running:
                s_info = container_stats.get(name, {})

                cpu        = float(s_info.get("cpu",        0.0))
                q_len      = float(s_info.get("queue",      0.0))
                latency_ms = float(s_info.get("latency_ms", 0.0))

                if cpu > global_highest_cpu:
                    global_highest_cpu = cpu

                curr_inc  = int(s_info.get("incoming",   0))
                curr_proc = int(s_info.get("processing", 0))
                now_ts    = time.time()
                chist = raw_counter_history.setdefault(
                    name, {"inc": deque(maxlen=COUNTER_CLASSIFY_WINDOW),
                           "proc": deque(maxlen=COUNTER_CLASSIFY_WINDOW)})
                chist["inc"].append(curr_inc)
                chist["proc"].append(curr_proc)
                modes = counter_mode.setdefault(
                    name, {"inc": "unknown", "proc": "unknown"})
                if len(chist["inc"]) >= 5:
                    modes["inc"] = classify_counter(chist["inc"])
                    modes["proc"] = classify_counter(chist["proc"])

                if modes["inc"] == "windowed":
                    inc_rate = float(max(0, curr_inc))
                else:
                    inc_rate = long_window_rate(name, "inc", curr_inc, now_ts)
                if modes["proc"] == "windowed":
                    proc_rate = float(max(0, curr_proc))
                else:
                    proc_rate = long_window_rate(name, "proc", curr_proc, now_ts)

                # ------------------------------------------------------
                # Queue-staleness: a frozen non-zero queue is a placeholder.
                # ------------------------------------------------------
                q_stale = update_queue_staleness(name, q_len)

                # ----------------------------------------------------------------------
                # PER-SERVICE LIVE DERIVATIVE CALCULATIONS & INITIALIZATION RULES
                # ----------------------------------------------------------------------
                obs_count_per_service[name] = obs_count_per_service.get(name, 0) + 1
                sample_idx = obs_count_per_service[name]

                dt_deriv = now_ts - last_ts_per_service.get(name, now_ts)
                last_ts_per_service[name] = now_ts

                prev_cpu = last_cpu_per_service.get(name, cpu)
                prev_vel = last_vel_per_service.get(name, 0.0)
                prev_q   = last_q_per_service.get(name, q_len)

                if dt_deriv < 0.1:
                    # Ignore extremely small intervals
                    cpu_velocity  = prev_vel
                    cpu_accel     = last_accel_per_service.get(name, 0.0)
                    q_growth_rate = last_q_growth_per_service.get(name, 0.0)
                else:
                    # Rule 1: Sample 1 -> velocity = 0.0, queue_growth = 0.0 (No previous data)
                    if sample_idx == 1:
                        cpu_velocity  = 0.0
                        q_growth_rate = 0.0
                    else:
                        cpu_velocity  = round((cpu - prev_cpu) / dt_deriv, 4)
                        q_growth_rate = round((q_len - prev_q) / dt_deriv, 4)

                    # Rule 2: Sample 1 & 2 -> acceleration = 0.0
                    if sample_idx <= 2:
                        cpu_accel = 0.0
                    else:
                        cpu_accel = round((cpu_velocity - prev_vel) / dt_deriv, 4)
                # ======== STORE FOR NEXT CYCLE ========
                last_cpu_per_service[name]      = cpu
                last_vel_per_service[name]      = cpu_velocity
                last_accel_per_service[name]    = cpu_accel
                last_q_per_service[name]        = q_len
                last_q_growth_per_service[name] = q_growth_rate

                if name not in all_cpu_history:
                    all_cpu_history[name] = deque(maxlen=600)
                all_cpu_history[name].append(cpu)
                hist = list(all_cpu_history[name])
                cpu_trend_5min  = round(float(np.mean(hist[-300:])) if len(hist) >= 300 else float(np.mean(hist)), 2)
                cpu_trend_10min = round(float(np.mean(hist)), 2)

                inc_duration = round(time.time() - spike_start_time, 1) if (spike_active and spike_start_time) else 0.0

                if name not in healthy_cpu_history:
                    healthy_cpu_history[name]   = deque(maxlen=600)
                    healthy_queue_history[name] = deque(maxlen=600)
                    healthy_qpi_history[name]   = deque(maxlen=600)
                    frozen_qref[name]           = 10.0 #Initialize Qref to 10.0 (will be updated when calibration complete)

                is_calibrated = len(healthy_cpu_history[name]) >= MIN_BASELINE_SAMPLES
                if not is_calibrated:
                    all_calibrated = False

                if is_calibrated and frozen_qref[name] == 10.0 and len(healthy_queue_history[name]) > 0:
                    # Freeze Qref only from a REAL distribution: a zero-variance
                    # queue history is a placeholder constant (or a fully idle
                    # service), and its P95 is meaningless. Leaving Qref at the
                    # default keeps QPI low instead of pinning it at 1.0; the
                    # freeze re-evaluates every tick, so Qref lazily snapshots
                    # once genuine queue variation appears.
                    q_hist = list(healthy_queue_history[name])
                    if float(np.std(q_hist)) > 0.05:
                        raw_qref = float(np.percentile(q_hist, 95))
                        frozen_qref[name] = raw_qref if raw_qref > 0 else 1.0
                qref = frozen_qref[name]

                # Authoritative QPI formula calculation shared with queue_analyzer
                # If the queue is a frozen placeholder constant (q_stale=True), effective queue is 0
                q_effective = 0.0 if q_stale else q_len
                qpi = calculate_qpi(q_effective, qref, inc_rate, proc_rate, epsilon=epsilon)

                state_data = service_states.setdefault(name, {"state": "CALIBRATING", "abnormal_count": 0})

                cpu_mean = cpu_std = cpu_p95 = cpu_p99 = 0.0
                queue_mean = queue_std = queue_p95 = queue_p99 = 0.0
                qpi_mean = qpi_std = qpi_p95 = qpi_p99 = 0.0
                cpu_zscore = queue_zscore = qpi_zscore = None
                predicted_state = "CALIBRATING"

                n_samples = len(healthy_cpu_history[name])

                if n_samples < MIN_BASELINE_SAMPLES:
                    tier = "CALIBRATING"
                elif n_samples < FULL_BASELINE_SAMPLES:
                    tier = "PROVISIONAL"
                else:
                    tier = "STATISTICAL"

                if tier == "CALIBRATING":
                    state_data["state"] = "CALIBRATING"
                    healthy_cpu_history[name].append(cpu)
                    # Never learn queue/QPI baselines from placeholder input.
                    if queue_signals_ok(q_stale):
                        healthy_queue_history[name].append(q_len)
                        healthy_qpi_history[name].append(qpi)

                else:
                    cpu_mean = float(np.mean(healthy_cpu_history[name]))
                    cpu_std  = float(np.std(healthy_cpu_history[name]))
                    cpu_p95  = float(np.percentile(healthy_cpu_history[name], 95))
                    cpu_p99  = float(np.percentile(healthy_cpu_history[name], 99))
                    # Zero-variance and micro-noise handling: enforce a 5.0% CPU noise floor so
                    # minor background OS jitter (0.5% -> 1.5%) doesn't yield an explosive Z-score.
                    effective_cpu_std = max(cpu_std, 5.0)
                    cpu_zscore = float((cpu - cpu_mean) / effective_cpu_std) if cpu_std > 0.001 else None

                    queue_mean = queue_std = queue_p95 = queue_p99 = 0.0
                    qpi_mean = qpi_std = qpi_p95 = qpi_p99 = 0.0
                    if len(healthy_queue_history[name]) >= MIN_BASELINE_SAMPLES:
                        queue_mean = float(np.mean(healthy_queue_history[name]))
                        queue_std  = float(np.std(healthy_queue_history[name]))
                        queue_p95  = float(np.percentile(healthy_queue_history[name], 95))
                        queue_p99  = float(np.percentile(healthy_queue_history[name], 99))
                        effective_q_std = max(queue_std, 2.0)
                        queue_zscore = float((q_len - queue_mean) / effective_q_std) if queue_std > 0.001 else None
                    else:
                        queue_zscore = None

                    if len(healthy_qpi_history[name]) >= MIN_BASELINE_SAMPLES:
                        qpi_mean   = float(np.mean(healthy_qpi_history[name]))
                        qpi_std    = float(np.std(healthy_qpi_history[name]))
                        qpi_p95    = float(np.percentile(healthy_qpi_history[name], 95))
                        qpi_p99    = float(np.percentile(healthy_qpi_history[name], 99))
                        effective_qpi_std = max(qpi_std, 0.1)
                        qpi_zscore = float((qpi - qpi_mean) / effective_qpi_std) if qpi_std > 0.001 else None
                    else:
                        qpi_zscore = None

                    cz_val   = cpu_zscore if cpu_zscore is not None else 0.0
                    qz_val   = queue_zscore if queue_zscore is not None else 0.0
                    qpiz_val = qpi_zscore if qpi_zscore is not None else 0.0

                    # Stale queue placeholders must not drive verdicts: their
                    # z-scores and dynamic thresholds describe the placeholder.
                    # CPU and real platform signals stay fully active.
                    q_ok     = queue_signals_ok(q_stale)
                    qz_eff   = qz_val if q_ok else 0.0
                    qpiz_eff = qpiz_val if q_ok else 0.0

                    # ----------------------------------------------------------------------
                    # DYNAMIC PER-SERVICE THRESHOLDS DERIVED FROM CALIBRATION BASELINE
                    # Calculates P95 / P99 & 2-sigma / 3-sigma thresholds dynamically per service.
                    # Bounded by realistic operational minimum floors to prevent idle false alarms.
                    # ----------------------------------------------------------------------
                    dyn_cpu_degraded = max(60.0, float(max(cpu_p95, cpu_mean + 2.0 * cpu_std)))
                    dyn_cpu_failed   = max(85.0, float(max(cpu_p99, cpu_mean + 3.0 * cpu_std)))

                    dyn_queue_degraded = max(5.0, float(max(queue_p95, queue_mean + 2.0 * queue_std)))
                    dyn_queue_failed   = max(15.0, float(max(queue_p99, queue_mean + 3.0 * queue_std)))

                    dyn_qpi_degraded = max(0.4, float(max(qpi_p95, qpi_mean + 2.0 * qpi_std)))
                    dyn_qpi_failed   = max(0.8, float(max(qpi_p99, qpi_mean + 3.0 * qpi_std)))

                    # Real severity check: Z-scores only trigger if physical values are significant
                    cz_severe   = (cz_val > 3.0 and cpu >= 70.0)
                    qz_severe   = (qz_eff > 3.0 and q_len >= 10.0)
                    qpiz_severe = (qpiz_eff > 3.0 and qpi >= 0.6)

                    cz_degraded   = (cz_val > 2.0 and cpu >= 50.0)
                    qz_degraded   = (qz_eff > 2.0 and q_len >= 4.0)
                    qpiz_degraded = (qpiz_eff > 2.0 and qpi >= 0.35)

                    if tier == "PROVISIONAL":
                        is_severe   = cz_severe or qz_severe or qpiz_severe
                        is_degraded = (cz_degraded or qz_degraded or qpiz_degraded) and not is_severe
                    else:
                        is_severe   = cz_severe or qz_severe or qpiz_severe or \
                                      (cpu >= dyn_cpu_failed and dyn_cpu_failed > cpu_mean) or \
                                      (q_ok and q_len >= dyn_queue_failed and dyn_queue_failed > queue_mean) or \
                                      (q_ok and qpi >= dyn_qpi_failed and dyn_qpi_failed > qpi_mean)
                        is_degraded = (not is_severe) and (
                            cz_degraded or qz_degraded or qpiz_degraded or
                            (cpu >= dyn_cpu_degraded and dyn_cpu_degraded > cpu_mean) or
                            (q_ok and q_len >= dyn_queue_degraded and dyn_queue_degraded > queue_mean) or
                            (q_ok and qpi >= dyn_qpi_degraded and dyn_qpi_degraded > qpi_mean)
                        )

                    is_normal = not is_severe and not is_degraded

                    state_data["abnormal_count"] = (
                        state_data["abnormal_count"] + 1 if is_severe
                        else max(0, state_data["abnormal_count"] - 1)
                    )
                    # Cap persistence so recovery after a real incident (or a
                    # transient false severe) takes a bounded number of ticks
                    # instead of unwinding one tick per severe tick suffered.
                    state_data["abnormal_count"] = min(10, state_data["abnormal_count"])

                    if is_severe and state_data.get("abnormal_start") is None:
                        state_data["abnormal_start"] = time.time()
                    elif not is_severe:
                        state_data["abnormal_start"] = None

                    prev_state = state_data["state"]

                    if state_data["abnormal_count"] >= 3:
                        new_state = "FAILED"
                    elif is_degraded or (state_data["abnormal_count"] > 0 and prev_state != "FAILED"):
                        new_state = "DEGRADED"
                    elif prev_state == "FAILED" and not is_severe and not is_degraded:
                        new_state = "RECOVERING"
                    elif prev_state == "RECOVERING" and state_data["abnormal_count"] == 0:
                        new_state = "HEALTHY"
                    else:
                        new_state = ("HEALTHY" if prev_state not in ["FAILED", "RECOVERING"]
                                     else ("HEALTHY" if is_normal else prev_state))

                    state_data["state"] = new_state
                    predicted_state = new_state

                    if predicted_state == "HEALTHY":
                        healthy_cpu_history[name].append(cpu)
                        # Never learn queue/QPI baselines from placeholder input.
                        if queue_signals_ok(q_stale):
                            healthy_queue_history[name].append(q_len)
                            healthy_qpi_history[name].append(qpi)

                # Global system state is derived after the loop from the FAILED-service ratio (see below).

                # -------------------------------------------------------
                # Cloude EXPERIMENT METADATA
                # -------------------------------------------------------
                injected_services = set(
                    s.strip() for s in incident_service.split(",")
                ) if spike_active and incident_service not in ("", "None") else set()

                fault_injected      = 1 if name in injected_services else 0
                is_patient_zero_svc = 1 if (spike_active and patient_zero == name) else 0

                # -------------------------------------------------------
                # REAL OBSERVED PLATFORM FAILURE SIGNALS
                # Derived from actual cloud platform events — NOT from
                # CPU/queue/latency thresholds.
                # -------------------------------------------------------
                plat = global_platform_signals.get(name, {})
                svc_unreachable   = int(plat.get("service_unreachable", 0))
                hlth_chk_failed   = int(plat.get("health_check_failed", 0))

                # Per-service /ping request error signals (tracked by fetch())
                svc_errors  = per_service_http_errors.get(name, 0) #Count of HTTP non-200 responses from /ping requests
                svc_timeouts = per_service_timeouts.get(name, 0)
                svc_sent    = max(per_service_requests_sent.get(name, 1), 1) # Total /ping requests sent (min 1 to avoid div-by-zero)
                err_rate    = round(svc_errors / svc_sent, 4)
                http_eps    = round(svc_errors / 1.0, 4)  # errors in last 1-second window
                req_timeout = int(svc_timeouts > 0)

                # Reset per-service window counters for next tick
                per_service_http_errors[name]   = 0
                per_service_timeouts[name]       = 0
                per_service_requests_sent[name] = 0

                # -------------------------------------------------------
                # actual_failure: ONLY from genuine platform failure signals
                # Zero numeric thresholds used. Completely event-driven.
                # -------------------------------------------------------
                actual_failure = int(
                    svc_unreachable         # /metrics unreachable (HTTP 5xx or connection refused)
                    or hlth_chk_failed      # /health reports target_reachable=false
                    or req_timeout          # connection / request timeout
                )

                # actual_degradation: observed HTTP errors while service remains reachable
                #actual_degradation = 1 if:
                #   - Service hasn't fully failed (still reachable) BUT
                #   - Observed HTTP errors (5xx, non-200 responses)
                actual_degradation = int(
                    actual_failure == 0 and (
                        svc_errors > 0       # HTTP 5xx / non-200 error signal observed
                        or err_rate > 0.0    # Non-zero error rate
                    )
                )

                detector_state = predicted_state
                predicted_state = combine_operational_state(detector_state, actual_failure)
                if actual_failure:
                    state_data["state"] = "FAILED"
                    state_data["abnormal_count"] = max(state_data["abnormal_count"], 3)

                observed_state = derive_observed_state(actual_failure, actual_degradation)
                previous_phase = incident_phase_history.get(name)
                incident_phase = derive_incident_phase(
                    tier, observed_state, fault_injected, previous_phase
                )
                incident_phase_history[name] = incident_phase

                logging.info(
                    f"[{predicted_state}] | {name} | CPU: {cpu:.1f}% | Q: {q_len:.1f} "
                    f"| \u03bb: {inc_rate:.1f} req/s | \u03bc: {proc_rate:.1f} req/s "
                    f"| Qref: {qref:.1f} | QPI: {qpi:.4f} "
                    f"| detector: {detector_state} | observed: {observed_state}"
                )

                # Stash row for canonical output
                service_meta_all = {s["name"]: s for s in load_services()}
                service_rows.append({
                    # 1. IDENTIFICATION
                    "timestamp":                float(time.time()),
                    "time":                     time.strftime('%H:%M:%S', time.localtime()),
                    "incident_id":              str(uuid.uuid4()),
                    "service":                  name,

                    # 1b. DEPLOYMENT METADATA
                    "cloud_provider":           service_meta_all.get(name, {}).get("platform", "unknown"),
                    "region":                   infer_region(service_meta_all.get(name, {}).get("base_url", ""),
                                                             service_meta_all.get(name, {}).get("platform", "unknown")),
                    "instance_id":              service_meta_all.get(name, {}).get("id", name),
                    "instance_count":           1,

                    # 2. RAW TELEMETRY
                    "cpu_percent":              round(cpu, 2),
                    "in_flight_queue":          round(q_len, 2),
                    "incoming_rate":            round(inc_rate, 2),
                    "processing_rate":          round(proc_rate, 2),
                    "latency_ms":               round(latency_ms, 2),
                    "workload_level":           derive_workload_level(inc_rate),

                    # 3. NORMALIZED FEATURES
                    "cpu_percent_norm":         round((cpu - cpu_mean) / cpu_std, 4) if cpu_std > 0.5 else 0.0,
                    "in_flight_queue_norm":     round(q_len / queue_p99, 4) if queue_p99 > 0 else 0.0,
                    "cpu_velocity_norm":        round(cpu_velocity / cpu_std, 4) if cpu_std > 0.5 else 0.0,

                    # 4. QUEUE DYNAMICS (Single arrival_processing_diff column = lambda - mu)
                    "queue_growth_rate":        q_growth_rate,
                    "arrival_processing_diff":  round(inc_rate - proc_rate, 2),
                    "processing_efficiency":    round(min(1.0, proc_rate / max(inc_rate, epsilon)), 4),
                    "overload_flag":            int(inc_rate > proc_rate),

                    # 4b. DATA QUALITY (counter semantics + placeholder detection)
                    "queue_stale":              int(q_stale),
                    "cpu_metric_suspect":       int(
                        not s_info.get("cpu_metric_present", False)
                        or (cpu == 0.0 and not svc_unreachable and
                            (inc_rate > 0.0 or proc_rate > 0.0 or q_len > 0.0))
                    ),
                    "incoming_counter_mode":    modes["inc"],
                    "processing_counter_mode":  modes["proc"],

                    # 5. TEMPORAL / DYNAMIC FEATURES
                    "cpu_velocity":             cpu_velocity,
                    "cpu_acceleration":         cpu_accel,
                    "cpu_trend_5min":           cpu_trend_5min,
                    "cpu_trend_10min":          cpu_trend_10min,
                    "cpu_5min_avg":             cpu_trend_5min,

                    # 5b. TIME-AHEAD CPU FORECAST (linear extrapolation from cpu_velocity, %/s)
                    "predicted_cpu_5min":       round(min(100.0, max(0.0, cpu + cpu_velocity * 300)), 2),
                    "predicted_cpu_10min":      round(min(100.0, max(0.0, cpu + cpu_velocity * 600)), 2),
                    "predicted_cpu_15min":      round(min(100.0, max(0.0, cpu + cpu_velocity * 900)), 2),

                    # 6. QUEUE PRESSURE (Single qpi column)
                    "qref":                     round(qref, 2),
                    "qpi":                      round(qpi, 4),
                    "cpu_pressure_index":       round(cpu / 100.0, 4),
                    "overall_cpu_queue_pressure": round(max(qpi, cpu / 100.0), 4),

                    # 7. STATISTICAL BASELINE METRICS
                    "baseline_tier":            tier,
                    "cpu_mean":                 round(cpu_mean, 2),
                    "cpu_std":                  round(cpu_std, 2),
                    "cpu_p95":                  round(cpu_p95, 2),
                    "cpu_p99":                  round(cpu_p99, 2),
                    "cpu_zscore":               round(cpu_zscore, 4) if cpu_zscore is not None else None,
                    "queue_mean":               round(queue_mean, 2),
                    "queue_std":                round(queue_std, 2),
                    "queue_p95":                round(queue_p95, 2),
                    "queue_p99":                round(queue_p99, 2),
                    "queue_zscore":             round(queue_zscore, 4) if queue_zscore is not None else None,
                    "qpi_mean":                 round(qpi_mean, 4),
                    "qpi_std":                  round(qpi_std, 4),
                    "qpi_p95":                  round(qpi_p95, 4),
                    "qpi_p99":                  round(qpi_p99, 4),
                    "qpi_zscore":               round(qpi_zscore, 4) if qpi_zscore is not None else None,
                    "abnormal_duration_seconds": round(time.time() - state_data["abnormal_start"], 1)
                                                   if state_data.get("abnormal_start") else 0.0,

                    # 8. EXPERIMENT METADATA
                    "fault_injected":           fault_injected,
                    "is_patient_zero":          is_patient_zero_svc,
                    "failing_service":          incident_service if incident_service else "",
                    "patient_zero":             patient_zero if patient_zero else "",
                    "incident_duration":        inc_duration,

                    # 9a. REAL OBSERVED PLATFORM FAILURE SIGNALS
                    "service_unreachable":      svc_unreachable,
                    "health_check_failed":      hlth_chk_failed,
                    "request_timeout":          req_timeout,
                    "http_errors_per_sec":      http_eps,
                    "error_rate":               err_rate,

                    # 9b. SYSTEM OUTCOME
                    "actual_degradation":       actual_degradation,
                    "actual_failure":           actual_failure,
                    "observed_state":           observed_state,
                    "detector_state":           detector_state,
                    "predicted_state":          predicted_state,
                    "system_state":             "",
                    "workload_state":           "",
                    "incident_phase":           incident_phase,

                    # 9c. EXPLICIT OVERLOAD TARGET (CPU>=90% or observed platform failure)
                    "overload":                 int(actual_failure == 1 or cpu >= 90.0),
                })

            # --- Global system state from the FAILED-service ratio ---
            # FAILED only when >=75% of reporting services fail; 51-74% shows
            # DANGEROUS; otherwise HEALTHY (CALIBRATING preserved while any
            # service still calibrates). A lone failing service no longer
            # flips the whole system to FAILED.
            n_failed = sum(1 for r in service_rows if r.get("predicted_state") == "FAILED")
            n_total = len(service_rows)
            if n_total > 0:
                failed_ratio = n_failed / n_total
                if failed_ratio >= 0.75:
                    global_predicted_state = "FAILED"
                elif failed_ratio >= 0.51:
                    global_predicted_state = "DANGEROUS"
                elif any(r.get("predicted_state") == "CALIBRATING" for r in service_rows):
                    global_predicted_state = "CALIBRATING"
                else:
                    global_predicted_state = "HEALTHY"

            # PASS 2 – stamp global states and append to canonical CSV
            if service_rows:
                csv_keys = list(service_rows[0].keys())
                file_exists = os.path.exists(CSV_FILE) and os.path.getsize(CSV_FILE) > 0
                if file_exists:
                    try:
                        with open(CSV_FILE, newline='', encoding='utf-8', errors='replace') as f:
                            old_header = next(csv.reader(f), [])
                        if list(old_header) != list(csv_keys):
                            migrate_csv_schema(CSV_FILE, csv_keys)
                            logging.warning(
                                f"[SCHEMA] Migrated final dataset in place to {len(csv_keys)} columns; "
                                "no archive CSV created."
                            )
                    except Exception as e:
                        logging.error(f"[SCHEMA] header check failed: {e}")
                        raise
                with open(CSV_FILE, mode='a', newline='') as f:
                    writer = csv.DictWriter(f, fieldnames=csv_keys)
                    if not file_exists:
                        writer.writeheader()
                    for row in service_rows:
                        row["system_state"]   = global_predicted_state
                        row["workload_state"] = normalize_workload_state(row.get("workload_state") or global_predicted_state)
                        writer.writerow(row)

            if all_calibrated and current_running and not baseline_ready.is_set():
                logging.info("--- CALIBRATION COMPLETE: Baseline Distributions Ready ---")
                baseline_ready.set()

            if current_running:
                calibrated_count = sum(
                    1 for c in current_running
                    if len(healthy_cpu_history.get(c, [])) >= MIN_BASELINE_SAMPLES
                )
                full_stat_count = sum(
                    1 for c in current_running
                    if len(healthy_cpu_history.get(c, [])) >= FULL_BASELINE_SAMPLES
                )
                spike_tag = f" | SPIKE [{incident_service}]" if spike_active else ""
                tier_tag  = (
                    "STATISTICAL" if full_stat_count == len(current_running)
                    else f"PROVISIONAL ({full_stat_count}/{len(current_running)} @ 300+)"
                    if calibrated_count == len(current_running)
                    else f"CALIBRATING  ({calibrated_count}/{len(current_running)} @ 60+)"
                )
                logging.info(
                    f"[{global_predicted_state:<10}] "
                    f"Running: {len(current_running)}/{len(containers)} svc | "
                    f"Tier: {tier_tag} | "
                    f"Peak CPU: {global_highest_cpu:.1f}%"
                    f"{spike_tag}"
                )

            services_dict = {}
            for row in service_rows:
                svc_name = row.get("service", "")
                if svc_name:
                    services_dict[svc_name] = row
            all_services = get_services()
            for svc in all_services:
                svc_id = svc.get("id", "")
                svc_name = svc.get("name", "")
                if svc_name and svc_name in services_dict and svc_id and svc_id not in services_dict:
                    services_dict[svc_id] = services_dict[svc_name]

            current_metrics = {
                "system_state": global_predicted_state,
                "workload_state": normalize_workload_state(global_predicted_state),
                "timestamp":    float(time.time()),
                "time":         time.strftime('%H:%M:%S', time.localtime()),
                "services":     services_dict
            }

        except Exception as e:
            logging.error(f"Metrics Loop Error: {e}")

        elapsed = time.time() - start_loop
        await asyncio.sleep(max(0, 1.0 - elapsed))

async def load_generator(session):
    """Send /ping requests to each service. Track per-service HTTP errors and timeouts."""
    logging.info("Starting Research Heartbeat (Multi-Cloud Load Generator)...")
    count = 0
    while True:
        if running_service_names:
            for target in running_service_names:
                base_url = discovered_ports.get(target)
                if base_url:
                    # Baseline operational load (3 req/s per service)
                    for _ in range(3):
                        asyncio.create_task(fetch(session, f"{base_url}/ping", service_name=target))

                    # Workload surge during fault injection (λ = 20–30 req/s against the targeted service).
                    # This is what causes natural queue build-up (λ > μ) and may trigger real timeouts/5xx.
                    if spike_active and incident_service not in ("", "None") and target in incident_service.split(","):
                        for _ in range(20):
                            asyncio.create_task(fetch(session, f"{base_url}/ping", service_name=target))

            if count % 10 == 0:
                spike_str = f" [Active Spike: {incident_service}]" if spike_active else ""
                logging.info(f"Heartbeat: Monitoring {len(running_service_names)} multi-cloud service(s){spike_str}")
        count += 1
        await asyncio.sleep(1)

async def spike_trigger(session):
    global incident_service, patient_zero, spike_active, spike_start_time
    logging.info("Spike Trigger waiting for CALIBRATION Phase to complete (60 samples)...")
    await baseline_ready.wait()
    logging.info("Spike Trigger unlocked! Experiments will now begin.")
    while True:
        if running_service_names and len(running_service_names) >= 2:
            mode    = random.choice(["SINGLE", "CASCADE", "SLOW"])
            targets = random.sample(running_service_names, 2)

            if mode == "SINGLE":
                logging.info(f"--- TRIGGERING 3-MINUTE AZURE SPIKE: {targets[0]} ---")
                incident_service  = targets[0]
                patient_zero      = targets[0]
                spike_active      = True
                spike_start_time  = time.time()
                asyncio.create_task(fetch(session, f"{discovered_ports[targets[0]]}/spike?duration=180"))
                await asyncio.sleep(182)
                spike_active     = False
                spike_start_time = None
                incident_service = "None"
                patient_zero     = "None"
                logging.info(f"--- EXPERIMENT END: {targets[0]} ---")

            elif mode == "CASCADE":
                logging.info(f"--- TRIGGERING 3-MINUTE CASCADE: {targets[0]} -> {targets[1]} ---")
                incident_service  = f"{targets[0]},{targets[1]}"
                patient_zero      = targets[0]
                spike_active      = True
                spike_start_time  = time.time()
                asyncio.create_task(fetch(session, f"{discovered_ports[targets[0]]}/spike?duration=180"))
                await asyncio.sleep(20)
                asyncio.create_task(fetch(session, f"{discovered_ports[targets[1]]}/spike?duration=160"))
                await asyncio.sleep(162)
                spike_active     = False
                spike_start_time = None
                incident_service = "None"
                patient_zero     = "None"
                logging.info(f"--- EXPERIMENT END: {targets[0]},{targets[1]} ---")

            elif mode == "SLOW":
                logging.info(f"--- TRIGGERING 3-MINUTE SLOW DEGRADATION: {targets[0]} ---")
                incident_service  = targets[0]
                patient_zero      = targets[0]
                spike_active      = True
                spike_start_time  = time.time()
                for _ in range(6):
                    asyncio.create_task(fetch(session, f"{discovered_ports[targets[0]]}/spike?duration=30"))
                    await asyncio.sleep(28)
                await asyncio.sleep(14)
                spike_active     = False
                spike_start_time = None
                incident_service = "None"
                patient_zero     = "None"
                logging.info(f"--- EXPERIMENT END: {targets[0]} ---")

        await asyncio.sleep(SPIKE_INTERVAL)

VALID_WORKLOAD_STATES = {"HEALTHY", "CPU_BOUND", "QUEUE_BOUND", "CRITICAL_OVERLOAD"}


def normalize_workload_state(value):
    """Keep top-level workload state aligned to the canonical four-state workload taxonomy."""
    if value in VALID_WORKLOAD_STATES:
        return value
    if value in {"FAILED", "DEGRADED", "RECOVERING", "CALIBRATING", "NORMAL", "OPERATIONAL"}:
        return "HEALTHY"
    return "HEALTHY"


def sanitize_for_json(obj):
    """
    Recursively replaces NaN and Infinity floats with None (json null)
    to ensure compliance with strict JSON standard (RFC 8259) in browser fetch.
    """
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    elif isinstance(obj, dict):
        return {k: sanitize_for_json(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [sanitize_for_json(v) for v in obj]
    return obj

async def get_data(request):
    if current_metrics is None:
        return web.json_response({"status": "initializing", "workload_state": "HEALTHY"})
    return web.json_response(sanitize_for_json(current_metrics))

async def handle_metrics(request):
    return web.json_response(sanitize_for_json(current_metrics), headers={'Access-Control-Allow-Origin': '*'})

async def download_csv(request):
    if os.path.exists(CSV_FILE):
        return web.FileResponse(CSV_FILE, headers={
            'Content-Disposition': 'attachment; filename="final_research_dataset.csv"',
            'Access-Control-Allow-Origin': '*'
        })
    return web.Response(text="CSV File not found", status=404, headers={'Access-Control-Allow-Origin': '*'})

async def csv_cleanup_task(interval_seconds=CSV_CLEANUP_INTERVAL):
    """
    Maintains dataset integrity. Never truncates final_research_dataset.csv to 0 bytes,
    preserving historical telemetry and observed failure events for machine learning training.
    """
    while True:
        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logging.error(f"CSV Cleanup Task Error: {e}")

async def start_background_tasks(app):
    session = aiohttp.ClientSession()
    app['session']          = session
    # Automated background workload traffic and CPU spike injection are disabled by default
    # Testing is performed manually on demand via the web console or CLI tools.
    if os.environ.get("AUTO_LOAD_ENABLED", "0").lower() in ("1", "true"):
        logging.info("[Background] AUTO_LOAD_ENABLED is set: starting automatic load_generator.")
        app['load_task'] = asyncio.create_task(load_generator(session))
    else:
        logging.info("[Background] Automatic workload traffic generator is DISABLED (manual testing mode).")

    if os.environ.get("AUTO_SPIKE_ENABLED", "0").lower() in ("1", "true"):
        logging.info("[Background] AUTO_SPIKE_ENABLED is set: starting automatic spike_trigger.")
        app['spike_task'] = asyncio.create_task(spike_trigger(session))
    else:
        logging.info("[Background] Automatic CPU spike injector is DISABLED (manual testing mode).")

    app['metrics_task']     = asyncio.create_task(metrics_collector())
    app['discovery_task']   = asyncio.create_task(discovery_task(session))
    app['stats_task']       = asyncio.create_task(stats_polling_task())
    app['csv_cleanup_task'] = asyncio.create_task(csv_cleanup_task(CSV_CLEANUP_INTERVAL))

async def cleanup_background_tasks(app):
    for task_name in ['load_task', 'spike_task', 'metrics_task', 'discovery_task', 'stats_task', 'csv_cleanup_task']:
        if task_name in app and not app[task_name].done():
            app[task_name].cancel()
    if 'session' in app:
        await app['session'].close()

PROJECT_ROOT = os.path.abspath(os.path.join(SCRIPT_DIR, '..'))
DIST_PATHS = [
    os.path.join(PROJECT_ROOT, 'frontend', 'dist'),
    os.path.join(SCRIPT_DIR, 'dist'),
    os.path.join(SCRIPT_DIR, 'frontend', 'dist')
]

FRONTEND_DIST = None
for p in DIST_PATHS:
    if os.path.exists(p) and os.path.isdir(p):
        FRONTEND_DIST = p
        break

routes = web.RouteTableDef()

@routes.get('/api/status')
@routes.get('/api/health')
async def handle_status(request):
    port = int(os.environ.get('PORT', 8081))
    return web.json_response({"status": "Backend is Online", "port": port})

@routes.get('/')
async def test_root(request):
    if FRONTEND_DIST:
        index_file = os.path.join(FRONTEND_DIST, 'index.html')
        if os.path.exists(index_file):
            return web.FileResponse(index_file)
    port = int(os.environ.get('PORT', 8081))
    return web.json_response({"status": "Backend is Online", "port": port})

@routes.get('/api/data')
async def get_data_wrapper(request):
    return await get_data(request)

@routes.get('/api/csv')
async def handle_get_csv(request):
    if os.path.exists(CSV_FILE):
        return web.FileResponse(CSV_FILE, headers={
            'Content-Type': 'text/plain; charset=utf-8',
            'Access-Control-Allow-Origin': '*'
        })
    return web.Response(text="CSV File not found", status=404, headers={'Access-Control-Allow-Origin': '*'})

@routes.get('/api/charts/{name}')
async def handle_get_chart(request):
    chart_name = request.match_info['name']
    valid_charts = {
        'empirical': 'qpi_empirical_validation.png',
        'ablation': 'qpi_ablation_comparison.png',
        'live': 'qpi_live_validation.png'
    }
    filename = valid_charts.get(chart_name)
    if not filename:
        return web.Response(text="Invalid chart name", status=404, headers={'Access-Control-Allow-Origin': '*'})
    
    chart_path = os.path.join(SCRIPT_DIR, filename)
    if os.path.exists(chart_path):
        return web.FileResponse(chart_path, headers={
            'Content-Type': 'image/png',
            'Access-Control-Allow-Origin': '*',
            'Cache-Control': 'no-cache, no-store, must-revalidate'
        })
    return web.Response(text="Chart PNG not found", status=404, headers={'Access-Control-Allow-Origin': '*'})

@routes.get('/api/charts/data/{name}')
async def handle_get_chart_data(request):
    """Serve chart data as JSON for interactive frontend rendering (Recharts)."""
    import pandas as pd
    chart_name = request.match_info['name']
    cors_h = {'Access-Control-Allow-Origin': '*'}

    try:
        if chart_name == 'empirical':
            csv_path = os.path.join(SCRIPT_DIR, 'empirical_validation_dataset.csv')
            if not os.path.exists(csv_path):
                return web.json_response({"error": "empirical_validation_dataset.csv not found. Run empirical_validation.py first."}, status=404, headers=cors_h)
            df = pd.read_csv(csv_path)
            # Select columns needed for the 5-panel chart
            cols = ['time_sec', 'cpu_percent', 'in_flight_queue', 'incoming_rate', 'processing_rate',
                    'qpi', 'response_time_ms', 'interval_errors', 'failure_status', 'workload_stage']
            if 'cpu_pi' in df.columns:
                cols.append('cpu_pi')
            else:
                df['cpu_pi'] = (df['cpu_percent'] / 100.0).round(4)
                cols.append('cpu_pi')
            available = [c for c in cols if c in df.columns]
            data = df[available].fillna(0).round(4).to_dict(orient='records')
            return web.json_response({"data": data, "total": len(data)}, headers=cors_h)

        elif chart_name == 'ablation':
            csv_path = os.path.join(SCRIPT_DIR, 'empirical_validation_dataset.csv')
            if not os.path.exists(csv_path):
                return web.json_response({"error": "empirical_validation_dataset.csv not found."}, status=404, headers=cors_h)
            df = pd.read_csv(csv_path)
            import numpy as np
            q = df['in_flight_queue']
            inc = df['incoming_rate']
            proc = np.maximum(df['processing_rate'], 0.001)
            # Derive Q_ref from P95 of healthy baseline
            if 'q_ref_frozen' in df.columns:
                q_ref = df['q_ref_frozen'].iloc[0]
            elif 'workload_stage' in df.columns:
                healthy_q = df[df['workload_stage'] == 'Low Load']['in_flight_queue']
                q_ref = max(1.0, float(np.percentile(healthy_q, 95))) if len(healthy_q) > 0 else 1.0
            else:
                q_ref = max(1.0, float(np.percentile(q.iloc[:max(10, int(len(df)*0.2))], 95)))
            df['qpi_queue'] = np.minimum(1.0, q / q_ref).round(4)
            df['qpi_rate'] = np.minimum(1.0, inc / proc).round(4)
            df['qpi_mult'] = np.minimum(1.0, (q / q_ref) * (inc / proc)).round(4)
            df['qpi_add'] = np.minimum(1.0, 0.5 * (q / q_ref) + 0.5 * np.minimum(1.0, inc / proc)).round(4)
            cols = ['time_sec', 'qpi_queue', 'qpi_rate', 'qpi_mult', 'qpi_add']
            data = df[cols].fillna(0).round(4).to_dict(orient='records')
            return web.json_response({"data": data, "total": len(data), "q_ref": round(q_ref, 2)}, headers=cors_h)

        elif chart_name == 'live':
            if not os.path.exists(CSV_FILE) or os.path.getsize(CSV_FILE) == 0:
                return web.json_response({"error": "final_research_dataset.csv is empty or not found."}, status=404, headers=cors_h)
            df = pd.read_csv(CSV_FILE, on_bad_lines='skip')
            cols = ['timestamp', 'service_name', 'cpu_percent', 'in_flight_queue', 'incoming_rate',
                    'processing_rate', 'queue_pressure_index', 'response_time_ms',
                    'http_errors_per_sec', 'incident_phase']
            available = [c for c in cols if c in df.columns]
            df_out = df[available].copy()
            # Add time_sec relative column
            if 'timestamp' in df_out.columns:
                ts = pd.to_numeric(df_out['timestamp'], errors='coerce')
                df_out['time_sec'] = (ts - ts.min()).round(1)
            # Downsample if very large (keep max 600 evenly spaced points)
            if len(df_out) > 600:
                step = max(1, len(df_out) // 600)
                df_out = df_out.iloc[::step].reset_index(drop=True)
            data = df_out.fillna(0).round(4).to_dict(orient='records')
            return web.json_response({"data": data, "total": len(data)}, headers=cors_h)

        else:
            return web.json_response({"error": f"Unknown chart: {chart_name}"}, status=404, headers=cors_h)
    except Exception as e:
        logging.error(f"Chart data endpoint error: {e}")
        return web.json_response({"error": str(e)}, status=500, headers=cors_h)

@routes.post('/api/charts/generate')
async def handle_generate_charts(request):
    try:
        proc1 = await asyncio.create_subprocess_exec(
            sys.executable, os.path.join(SCRIPT_DIR, 'empirical_validation.py'),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        await proc1.communicate()

        if os.path.exists(CSV_FILE) and os.path.getsize(CSV_FILE) > 0:
            proc2 = await asyncio.create_subprocess_exec(
                sys.executable, os.path.join(SCRIPT_DIR, 'empirical_validation.py'),
                '--csv', CSV_FILE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            await proc2.communicate()

        # Copy regenerated PNGs into frontend/public/charts/ for static serving
        import shutil
        frontend_charts_dir = os.path.join(SCRIPT_DIR, '..', 'frontend', 'public', 'charts')
        os.makedirs(frontend_charts_dir, exist_ok=True)
        copy_map = {
            'qpi_empirical_validation.png': 'empirical.png',
            'qpi_ablation_comparison.png': 'ablation.png',
            'qpi_live_validation.png': 'live.png'
        }
        for src_name, dst_name in copy_map.items():
            src_path = os.path.join(SCRIPT_DIR, src_name)
            if os.path.exists(src_path):
                shutil.copy2(src_path, os.path.join(frontend_charts_dir, dst_name))

        return web.json_response({"status": "success", "message": "Charts regenerated successfully!"}, headers={'Access-Control-Allow-Origin': '*'})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500, headers={'Access-Control-Allow-Origin': '*'})

@routes.get('/api/services')
async def handle_get_services(request):
    services = get_services()
    return web.json_response({"services": services})

@routes.get('/api/benchmark/status')
async def handle_benchmark_status(request):
    """Whether a live benchmark run is in progress (survives UI navigation)."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    running = bool(_benchmark_state["running"])
    started = _benchmark_state["started"]
    return web.json_response({
        "running": running,
        "started": started,
        "elapsed": round(time.time() - started, 1) if running and started else 0.0,
    }, headers=cors_h)


@routes.post('/api/benchmark/run')
async def handle_run_benchmark(request):
    """Runs the benchmark scripts live and returns their current terminal output."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    if _benchmark_state["running"]:
        return web.json_response({"error": "A benchmark run is already in progress."}, status=409, headers=cors_h)
    _benchmark_state["running"] = True
    _benchmark_state["started"] = time.time()
    res_data = {}
    try:
        empirical_script = os.path.join(SCRIPT_DIR, 'empirical_validation.py')
        test_script = os.path.join(SCRIPT_DIR, 'test', 'feature_sets_test.py')

        empirical_proc = await asyncio.create_subprocess_exec(
            sys.executable, empirical_script, '--models',
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        empirical_stdout, empirical_stderr = await empirical_proc.communicate()
        empirical_text = empirical_stdout.decode('utf-8', errors='ignore')
        if empirical_stderr:
            empirical_text += "\n--- STDERR ---\n" + empirical_stderr.decode('utf-8', errors='ignore')

        test_proc = await asyncio.create_subprocess_exec(
            sys.executable, test_script,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        test_stdout, test_stderr = await test_proc.communicate()
        feature_text = test_stdout.decode('utf-8', errors='ignore')
        if test_stderr:
            feature_text += "\n--- STDERR ---\n" + test_stderr.decode('utf-8', errors='ignore')

        # The dashboard renders the comparison table above; keep terminal logs from repeating it.
        def strip_model_report_block(text: str) -> str:
            pattern = re.compile(
                r"(?ms)^\s*=+\s*\n\s*RESEARCH NOVELTY EXPERIMENT: FEATURE REPRESENTATIONS \(MODELS A - E\)\s*\n.*?\n\s*=+\s*(?:\n|$)",
                re.MULTILINE,
            )
            return pattern.sub("", text).strip()

        empirical_text = strip_model_report_block(empirical_text)
        feature_text = strip_model_report_block(feature_text)

        test_dir = os.path.join(SCRIPT_DIR, "test")
        test_file = os.path.join(test_dir, "feature_sets_test.py")
        if test_dir not in sys.path:
            sys.path.insert(0, test_dir)
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("feature_sets_test", test_file)
            if spec and spec.loader:
                feature_mod = importlib.util.module_from_spec(spec)
                sys.modules["feature_sets_test"] = feature_mod
                spec.loader.exec_module(feature_mod)
                evaluate_fn = getattr(feature_mod, "evaluate_5_models")
            else:
                import feature_sets_test  # type: ignore
                evaluate_fn = feature_sets_test.evaluate_5_models
        except Exception:
            import feature_sets_test  # type: ignore
            evaluate_fn = feature_sets_test.evaluate_5_models
        res_df = await asyncio.to_thread(evaluate_fn)
        # DataFrame records contain NumPy scalars, which aiohttp's JSON encoder cannot serialize.
        results_list = []
        for record in res_df.to_dict(orient='records'):
            normalized = {
                key: (value.item() if isinstance(value, np.generic) else value)
                for key, value in record.items()
            }
            normalized.update({
                'model':                 normalized.get('model_name'),
                'f1':                    normalized.get('f1_score', 0.0),
                'threshold':             normalized.get('threshold', 0.5),
                'mean_lead_s':           normalized.get('lead_time', 0.0),
                # New auxiliary metrics from the improved feature_sets_test.py
                'false_alarms_per_hour': normalized.get('false_alarms_per_hour', 0.0),
                'accuracy':              normalized.get('accuracy', None),
            })
            results_list.append(normalized)

        raw_output = (empirical_text + "\n\n" + feature_text)
        raw_output = strip_model_report_block(raw_output)
        raw_output = re.sub(r"(?m)^\s*--- STDERR ---\s*$\n+", "", raw_output)
        raw_output = re.sub(r"(?m)^\s*===\s*empirical_validation\.py\s*--models\s*===\s*$", "", raw_output)
        raw_output = re.sub(r"(?m)^\s*===\s*feature_sets_test\.py\s*===\s*$", "", raw_output)
        raw_output = re.sub(r"(?m)^\s*===\s*.*?\s*===\s*$", "", raw_output)
        raw_output = re.sub(r"\n{3,}", "\n\n", raw_output).strip()
        if not raw_output:
            # Scripts printed only the comparison table (stripped above) —
            # fall back to the full logs so the terminal box is never empty.
            raw_output = re.sub(r"\n{3,}", "\n\n", (empirical_text + "\n\n" + feature_text)).strip()

        res_data = {
            "status": "success",
            "results": results_list,
            "raw_output": raw_output,
            "empirical_output": empirical_text.strip(),
            "feature_sets_output": feature_text.strip(),
            "timestamp": time.time()
        }

        return web.json_response(res_data, headers=cors_h)
    except Exception as e:
        logging.error(f"Benchmark execution error: {e}")
        return web.json_response({"error": str(e)}, status=500, headers=cors_h)
    finally:
        # Persist fresh results so "Load cached results" never serves fossils.
        try:
            if res_data.get("status") == "success":
                cache_path = os.path.join(SCRIPT_DIR, 'test', 'benchmark_results.json')
                with open(cache_path, 'w') as f:
                    json.dump({"status": "success", "results": res_data.get("results", []),
                               "timestamp": res_data.get("timestamp", time.time())}, f)
        except Exception as e:
            logging.error(f"Could not write benchmark cache: {e}")
        _benchmark_state["running"] = False
        _benchmark_state["started"] = None

@routes.get('/api/benchmark/results')
async def handle_get_benchmark_results(request):
    cors_h = {'Access-Control-Allow-Origin': '*'}
    cache_path = os.path.join(SCRIPT_DIR, 'test', 'benchmark_results.json')
    if os.path.exists(cache_path):
        try:
            with open(cache_path, 'r') as f:
                data = json.load(f)
            return web.json_response(data, headers=cors_h)
        except Exception:
            pass
    return web.json_response({"error": "No benchmark results found. Click 'RUN LIVE BENCHMARK' to evaluate."}, status=404, headers=cors_h)

@routes.post('/api/services')
async def handle_add_service(request):
    try:
        data = await request.json()
        session = request.app.get('session')

        base_url = (data.get("base_url") or "").strip()
        data["base_url"] = base_url
        if not data.get("id"):
            data["id"] = (data.get("name") or _suggest_name(base_url)).strip()
        if not data.get("name"):
            data["name"] = data["id"]
        if base_url and session:
            try:
                data["status"] = await check_service_connectivity(session, base_url)
            except Exception:
                data["status"] = "unknown"
        data["last_checked"] = time.strftime('%Y-%m-%dT%H:%M:%S')

        success, msg, svc = add_service(data)
        if not success:
            return web.json_response({"error": msg}, status=400)

        return web.json_response({
            "message": msg,
            "service": svc,
            "auto_update": "Saved to services_config.json. Backend discovery_task picks it up within ~10s; no restart needed.",
        }, status=201)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

@routes.put('/api/services/{id}')
async def handle_update_service(request):
    try:
        service_id = request.match_info['id']
        data = await request.json()
        session = request.app.get('session')

        base_url = (data.get("base_url") or "").strip()
        if base_url:
            data["base_url"] = base_url
            if session:
                try:
                    data["status"] = await check_service_connectivity(session, base_url)
                except Exception:
                    data["status"] = "unknown"
            data["last_checked"] = time.strftime('%Y-%m-%dT%H:%M:%S')

        success, msg, svc = update_service(service_id, data)
        if not success:
            return web.json_response({"error": msg}, status=400)

        return web.json_response({"message": msg, "service": svc})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

@routes.delete('/api/services/{id}')
async def handle_delete_service(request):
    try:
        service_id = request.match_info['id']
        success, msg = delete_service(service_id)
        if not success:
            return web.json_response({"error": msg}, status=404)
        return web.json_response({"message": msg})
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500)

@routes.post('/api/services/check')
async def handle_check_service(request):
    """Live URL validation + connectivity probe WITHOUT saving.

    Used by the web UI while the user types a microservice link, so they get
    instant feedback before the service is written to services_config.json.
    """
    cors_h = {'Access-Control-Allow-Origin': '*'}
    try:
        data = await request.json()
        base_url = (data.get("base_url") or "").strip()
        ok, msg = validate_service_url(base_url)
        if not ok:
            return web.json_response({"valid": False, "status": "invalid_url", "detail": msg}, headers=cors_h)
        session = request.app.get('session')
        status = "unknown"
        if session:
            status = await check_service_connectivity(session, base_url)
        return web.json_response({
            "valid": True,
            "status": status,
            "detail": f"URL valid. Live probe: {status}.",
            "suggested_platform": _suggest_platform(data.get("name", ""), base_url),
            "suggested_name": _suggest_name(base_url),
        }, headers=cors_h)
    except Exception as e:
        return web.json_response({"valid": False, "status": "error", "detail": str(e)}, status=500, headers=cors_h)


def _suggest_platform(name, base_url):
    blob = f"{name or ''} {base_url or ''}".lower()
    if "azurecontainerapps.io" in blob or "azure" in blob:
        return "azure"
    if "onrender.com" in blob or "render" in blob:
        return "render"
    if "railway" in blob:
        return "railway"
    try:
        if re.match(r"^https?://\d+\.\d+\.\d+\.\d+", (base_url or "").strip()):
            return "oracle"
    except Exception:
        pass
    return "other"


def _suggest_name(base_url):
    try:
        host = urlparse((base_url or "").strip()).hostname or ""
        first = host.split(".")[0] if host else ""
        return re.sub(r"[^a-zA-Z0-9_-]", "-", first).strip("-") or "microservice"
    except Exception:
        return "microservice"


@routes.get('/api/config')
async def handle_get_config(request):
    """Return the raw services_config.json plus live discovery state.

    The web UI "Configuration" panel renders this directly so users can see
    exactly what was auto-written after they add a microservice link.
    """
    cors_h = {'Access-Control-Allow-Origin': '*'}
    try:
        raw = {}
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                raw = json.load(f)
        return web.json_response({
            "file": CONFIG_FILE,
            "config": raw,
            "discovered": list(discovered_ports.keys()),
            "running": list(running_service_names),
            "enabled_count": len(get_enabled_services()),
            "stacks": dict(service_stacks),
            "auto_update_note": "Backend discovery_task re-reads this file every 10s; no restart needed.",
        }, headers=cors_h)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=500, headers=cors_h)


# Track fire-and-forget experiment subprocesses so the UI can show status.
_experiment_state = {"workload": None, "spike": None}

# Live benchmark runs for minutes inside one POST; track it so the UI can
# show progress across navigation and refuse overlapping runs.
_benchmark_state = {"running": False, "started": None}


def _experiment_status(kind):
    proc = _experiment_state.get(kind)
    if proc is None:
        return {"running": False}
    running = proc.returncode is None
    info = {"running": running, "pid": proc.pid, "returncode": proc.returncode}
    if not running:
        _experiment_state[kind] = None
    return info


@routes.get('/api/experiments/status')
async def handle_experiments_status(request):
    cors_h = {'Access-Control-Allow-Origin': '*'}
    return web.json_response({
        "workload": _experiment_status("workload"),
        "spike": _experiment_status("spike"),
        "spike_active": spike_active,
        "incident_service": incident_service,
        "patient_zero": patient_zero,
    }, headers=cors_h)


@routes.post('/api/experiments/workload')
async def handle_run_workload(request):
    """Start workload_generator.py in the background (non-blocking, manual test)."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    try:
        if _experiment_status("workload").get("running"):
            return web.json_response({"error": "A workload run is already in progress."}, status=409, headers=cors_h)
        try:
            data = await request.json()
        except Exception:
            data = {}
        level = str(data.get("level", "medium"))
        duration = float(data.get("duration", 60))
        rps = data.get("rps")
        mode = data.get("mode")
        steps = data.get("steps")
        script = os.path.join(SCRIPT_DIR, "experiments", "workload_generator.py")
        args = [sys.executable, script, "--level", level, "--duration", str(duration)]
        if rps:
            args += ["--rps", str(rps)]
        if mode:
            args += ["--mode", str(mode)]
        if steps:
            args += ["--steps", str(steps)]
        proc = await asyncio.create_subprocess_exec(*args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        _experiment_state["workload"] = proc
        logging.info(f"[Experiments API] Manual workload started: {' '.join(args)} (pid={proc.pid})")
        return web.json_response({"status": "started", "pid": proc.pid, "args": args}, headers=cors_h)
    except Exception as e:
        logging.error(f"Workload experiment error: {e}")
        return web.json_response({"error": str(e)}, status=500, headers=cors_h)


@routes.post('/api/experiments/workload/stop')
async def handle_stop_workload(request):
    """Stop running workload generator process."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    proc = _experiment_state.get("workload")
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.sleep(0.2)
            if proc.returncode is None:
                proc.kill()
            logging.info(f"[Experiments API] Manual workload process {proc.pid} stopped.")
        except Exception as e:
            logging.warning(f"Error terminating workload process: {e}")
    _experiment_state["workload"] = None
    return web.json_response({"status": "stopped"}, headers=cors_h)


@routes.post('/api/experiments/spike')
async def handle_run_spike(request):
    """Trigger spike_injector.py in the background (non-blocking, manual test)."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    global incident_service, patient_zero, spike_active, spike_start_time
    try:
        if _experiment_status("spike").get("running"):
            return web.json_response({"error": "A spike run is already in progress."}, status=409, headers=cors_h)
        try:
            data = await request.json()
        except Exception:
            data = {}
        duration = float(data.get("duration", 60))
        service = (data.get("service") or "").strip()
        all_flag = bool(data.get("all", not service))
        mode = data.get("mode")
        steps = data.get("steps")
        script = os.path.join(SCRIPT_DIR, "experiments", "spike_injector.py")
        args = [sys.executable, script, "--duration", str(duration)]
        if service and not all_flag:
            args += ["--service", service]
        else:
            args.append("--all")
        if mode:
            args += ["--mode", str(mode)]
        if steps:
            args += ["--steps", str(steps)]
        proc = await asyncio.create_subprocess_exec(*args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        _experiment_state["spike"] = proc

        # Track active spike in platform telemetry
        spike_active = True
        spike_start_time = time.time()
        incident_service = service if (service and not all_flag) else "All"
        patient_zero = service if (service and not all_flag) else (running_service_names[0] if running_service_names else "All")

        async def _track_manual_spike(p):
            global spike_active, spike_start_time, incident_service, patient_zero
            try:
                await p.wait()
            finally:
                spike_active = False
                spike_start_time = None
                incident_service = "None"
                patient_zero = "None"
                logging.info("[Experiments API] Manual spike completed.")

        asyncio.create_task(_track_manual_spike(proc))
        logging.info(f"[Experiments API] Manual spike started: {' '.join(args)} (pid={proc.pid}) target={incident_service}")
        return web.json_response({"status": "started", "pid": proc.pid, "args": args, "target": incident_service}, headers=cors_h)
    except Exception as e:
        logging.error(f"Spike experiment error: {e}")
        return web.json_response({"error": str(e)}, status=500, headers=cors_h)


@routes.post('/api/experiments/spike/stop')
async def handle_stop_spike(request):
    """Stop running spike injector process and reset incident state."""
    cors_h = {'Access-Control-Allow-Origin': '*'}
    global incident_service, patient_zero, spike_active, spike_start_time
    proc = _experiment_state.get("spike")
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.sleep(0.2)
            if proc.returncode is None:
                proc.kill()
            logging.info(f"[Experiments API] Manual spike process {proc.pid} stopped.")
        except Exception as e:
            logging.warning(f"Error terminating spike process: {e}")
    spike_active = False
    spike_start_time = None
    incident_service = "None"
    patient_zero = "None"
    _experiment_state["spike"] = None
    return web.json_response({"status": "stopped"}, headers=cors_h)

# FRONTEND SPA STATIC ASSET ROUTING (CLOUD DEPLOYMENT SUPPORT)
if FRONTEND_DIST:
    logging.info(f"Serving frontend static files from {FRONTEND_DIST}")
    assets_dir = os.path.join(FRONTEND_DIST, 'assets')
    if os.path.exists(assets_dir):
        routes.static('/assets', assets_dir)

    @routes.get('/{path:.*}')
    async def handle_spa_fallback(request):
        if request.path.startswith('/api/'):
            return web.json_response({"error": "API route not found"}, status=404)
        
        req_path = request.path.lstrip('/')
        target_file = os.path.join(FRONTEND_DIST, req_path)
        if req_path and os.path.exists(target_file) and os.path.isfile(target_file):
            return web.FileResponse(target_file)
        
        index_file = os.path.join(FRONTEND_DIST, 'index.html')
        if os.path.exists(index_file):
            return web.FileResponse(index_file)
        return web.Response(text="Frontend index.html not found", status=404)

@web.middleware
async def cors_middleware(request, handler):
    try:
        response = await handler(request)
    except web.HTTPException as ex:
        response = ex
    except Exception as e:
        response = web.Response(status=500, text=str(e))
    response.headers['Access-Control-Allow-Origin'] = '*'
    response.headers['Access-Control-Allow-Methods'] = 'GET, POST, PUT, DELETE, OPTIONS'
    response.headers['Access-Control-Allow-Headers'] = 'Content-Type, Authorization'
    if request.method == 'OPTIONS':
        return web.Response(status=200, headers=response.headers)
    return response

app = web.Application(middlewares=[cors_middleware])
app.add_routes(routes)
app.on_startup.append(start_background_tasks)
app.on_cleanup.append(cleanup_background_tasks)

if __name__ == "__main__":
    port = int(os.environ.get('PORT', 8081))
    logging.info(f"Starting Queue-Aware CPU Spike Analyzer backend on port {port}...")
    web.run_app(app, host='0.0.0.0', port=port)

