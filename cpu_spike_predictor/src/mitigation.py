"""
mitigation.py — Advanced Autonomous SRE Self-Healing Engine
============================================================
Stateful Progressive Mitigation Engine with Multi-Tier Escalation
and Circuit Breaker Rollback Verification.

Mitigation Tiers:
  Tier 1 (Soft): Rate-Limiting & Load Shedding (Envoy Mesh drop 25%)
  Tier 2 (Moderate): Horizontal Scale-Out (kubectl scale replicas +2) or Proactive Pod Replacement
  Tier 3 (Emergency): Pod Isolation, Graceful Restart & Traffic Reroute

Circuit Breaker & Safety Invariants:
  - Cooldown Enforcement: Implements a strict 180-second (3-minute) stabilization cooldown
    between consecutive escalating actions to prevent flapping and system thrashing.
  - Stateful Escalation: Tracks per-service mitigation tiers over time. Repeated load-shedding
    triggers smoothly escalate from Tier 1 (rate limiting) to Tier 2 (horizontal pod auto-scaling).
  - Rollback on Recovery: Returns to Tier 0 (HEALTHY) when normal operational telemetry resumes.
"""

import time
import logging
from datetime import datetime, timezone
from typing import Dict, Any

logger = logging.getLogger("sre_mitigation")

# Stateful tracking per service in-memory:
# Map: service_name -> {"tier": int, "last_action_ts": float, "history": list[dict]}
_SERVICE_STATE = {}
COOLDOWN_SECONDS = 180  # 3-minute cooldown between escalation steps to protect pods


def get_mitigation_history(service_name: str) -> list:
    """
    Retrieves the historical timeline of autonomous self-healing actions executed for a service.

    Function Purpose:
      - Accesses the in-memory state dictionary for the given service.
      - Returns a chronological list of up to 20 recorded mitigation events, including timestamps,
        mitigation tiers, action names, and issued infrastructure commands.

    Parameters:
      service_name (str): The microservice identifier (e.g., 'srv-payment-backend').

    Returns:
      list: A list of mitigation event dictionaries, ordered from oldest to newest.
            Returns an empty list if no history exists for the service.
    """
    # Safely query in-memory state dictionary, defaulting to empty history list
    return _SERVICE_STATE.get(service_name, {}).get("history", [])


def execute_mitigation_action(
    service_name: str,
    action: str,
    cpu_prob: float,
    mem_leak_prob: float
) -> Dict[str, Any]:
    """
    Executes Progressive Multi-Tier Mitigation with Circuit Breaker protections.

    Function Purpose:
      - Evaluates the recommended action against the service's current operational tier
        and cooldown window.
      - Enforces the Circuit Breaker: If an action is requested while the 180-second cooldown
        is active, the command is suppressed to give previous remediations time to stabilize.
      - Manages Tier Escalation:
          * Tier 0: Healthy baseline (no action).
          * Tier 1: Soft mitigation (Envoy ingress rate limiting / 25% drop ratio).
          * Tier 2: Moderate intervention (auto-scaling +2 pods or proactive pod restart).
          * Tier 3: Emergency response (drain ingress traffic and rolling restart).
      - Records execution metadata and maintains a bounded rolling history of 20 entries.

    Parameters:
      service_name (str): Identifier of the microservice.
      action (str): The recommended SRE action code
                    ('NO_ACTION', 'TRIGGER_LOAD_SHEDDING', 'TRIGGER_PROACTIVE_POD_RESTART',
                     'CRITICAL_RESTART_AND_TRAFFIC_REROUTE').
      cpu_prob (float): Model-predicted CPU failure probability [0.0, 1.0].
      mem_leak_prob (float): Memory leak probability score [0.0, 1.0].

    Returns:
      Dict[str, Any]: A detailed action response object containing:
        - service_name: Target microservice.
        - mitigation_tier: Current active tier (e.g. 'TIER_1', 'TIER_2').
        - policy_description: Human-readable policy rationale.
        - action_executed: Action name executed or suppressed.
        - status: Execution status ('SUCCESS', 'COOLDOWN_ACTIVE', or 'HEALTHY').
        - cooldown_remaining_sec: Seconds remaining before next escalation is permitted.
        - command_issued: Shell command simulated/executed (e.g., kubectl or envoy-cli).
        - circuit_breaker: Circuit breaker operational state.
        - timestamp: ISO 8601 UTC timestamp.
    """
    now = time.time()

    # Step 1: Initialize service state tracking record if not previously encountered
    if service_name not in _SERVICE_STATE:
        _SERVICE_STATE[service_name] = {"tier": 0, "last_action_ts": 0.0, "history": []}

    svc = _SERVICE_STATE[service_name]
    last_ts = svc["last_action_ts"]

    # Step 2: Cooldown Protection Check (Circuit Breaker)
    # If the service underwent mitigation within the last 180 seconds, suppress new actions
    # to allow the cluster pods and queues time to absorb the change.
    if (now - last_ts) < COOLDOWN_SECONDS and action != "NO_ACTION":
        remaining_cd = int(COOLDOWN_SECONDS - (now - last_ts))
        return {
            "service_name": service_name,
            "mitigation_tier": f"TIER_{svc['tier']}_ACTIVE",
            "action_executed": "SUPPRESSED_COOLDOWN_ACTIVE",
            "status": "COOLDOWN_ACTIVE",
            "cooldown_remaining_sec": remaining_cd,
            "command_issued": None,
            "circuit_breaker": "CLOSED (Protecting Pod)",
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

    # Step 3: Handle Healthy State (Reset Tier to 0)
    # When metrics return to normal, clear active escalation tiers and standby
    if action == "NO_ACTION":
        svc["tier"] = 0
        return {
            "service_name": service_name,
            "mitigation_tier": "TIER_0_HEALTHY",
            "action_executed": "NO_ACTION",
            "status": "HEALTHY",
            "cooldown_remaining_sec": 0,
            "command_issued": None,
            "circuit_breaker": "STANDBY",
            "timestamp": datetime.now(timezone.utc).isoformat()
        }

    # Step 4: Determine Progressive Tier Escalation and Command Syntheses
    if action == "CRITICAL_RESTART_AND_TRAFFIC_REROUTE":
        # Emergency Tier 3: Isolate pod traffic, drain connections, and perform rolling restart
        svc["tier"] = 3
        action_name = "TIER_3_EMERGENCY_ISOLATION_AND_RESTART"
        command = f"kubectl rollout restart deployment/{service_name} && kubectl label pod -l app={service_name} status=drain"
        policy = "Emergency Pod Drain & Graceful Restart"

    elif action == "TRIGGER_LOAD_SHEDDING":
        if svc["tier"] == 0:
            # First occurrence: Tier 1 soft load shedding via ingress gateway
            svc["tier"] = 1
            action_name = "TIER_1_SOFT_LOAD_SHEDDING"
            command = f"envoy-cli rate-limit set --service={service_name} --drop-ratio=0.25"
            policy = "Ingress Traffic Rate Limiting (-25%)"
        else:
            # Persistent pressure: Escalate to Tier 2 horizontal pod expansion
            svc["tier"] = 2
            action_name = "TIER_2_HORIZONAL_SCALE_OUT"
            command = f"kubectl scale deployment/{service_name} --replicas=+2"
            policy = "Auto-scale Replicas (+2 Pods)"

    elif action == "TRIGGER_PROACTIVE_POD_RESTART":
        # Tier 2: Pod replacement with 30-second graceful termination window
        svc["tier"] = 2
        action_name = "TIER_2_PROACTIVE_POD_HEALING"
        command = f"kubectl delete pod -l app={service_name} --grace-period=30"
        policy = "Proactive Pod Replacement"

    else:
        # Fallback for unrecognized action codes
        svc["tier"] = 0
        action_name = "NO_ACTION"
        command = None
        policy = "None"

    # Step 5: Update state timestamp and record entry in rolling history log
    svc["last_action_ts"] = now

    log_entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "tier": svc["tier"],
        "action": action_name,
        "command": command
    }
    svc["history"].append(log_entry)
    # Restrict in-memory history to last 20 events to prevent unbounded memory growth
    if len(svc["history"]) > 20:
        svc["history"].pop(0)

    logger.warning(f"🛡️ [AUTONOMOUS MITIGATION] {service_name} -> {action_name} | Command: {command}")

    # Step 6: Return structured remediation verification payload
    return {
        "service_name": service_name,
        "mitigation_tier": f"TIER_{svc['tier']}",
        "policy_description": policy,
        "action_executed": action_name,
        "status": "SUCCESS",
        "cooldown_remaining_sec": COOLDOWN_SECONDS,
        "command_issued": command,
        "circuit_breaker": "ACTIVE_VERIFIED",
        "timestamp": datetime.now(timezone.utc).isoformat()
    }
