"""
Workload generator for CPU-overload experiments.

Sends configurable-rate HTTP traffic to every enabled service in
services_config.json so the sidecars record realistic
incoming/processing rates, latency, and CPU behavior.

Usage examples:
    python workload_generator.py --level low     --duration 120
    python workload_generator.py --level high    --duration 300
    python workload_generator.py --rps 200       --duration 180
    python workload_generator.py --level medium  --duration 60 --path /

    # Gradual ramp-up mode (for ML training data -- smooth load transitions)
    python workload_generator.py --level high --duration 300 --mode gradual

Levels: low=10 rps, medium=50 rps, high=100 rps, very_high=200 rps
(rate is split evenly across enabled services)

Modes:
  instant  (default) -- start at full RPS immediately
  gradual             -- ramp from ~10% of target RPS up to 100%,
                         hold at peak, then ramp back down.
                         Produces NORMAL -> PRE_FAILURE -> FAILURE -> RECOVERY
                         transitions in the CSV for ML label quality.
"""

import argparse
import asyncio
import json
import os
import time

import aiohttp

LEVELS = {"low": 10, "medium": 50, "high": 100, "very_high": 200}

CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "services_config.json",
)


def load_targets():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return [
        s["base_url"].rstrip("/")
        for s in cfg.get("services", [])
        if s.get("enabled", True) and s.get("base_url", "").startswith("http")
    ]


async def hammer(session, url, path, rps_per_service, duration):
    """Send requests at a fixed rate for `duration` seconds."""
    interval = 1.0 / max(rps_per_service, 0.1)
    end = time.monotonic() + duration
    sent = 0
    while time.monotonic() < end:
        try:
            async with session.get(url + path, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                await resp.read()
        except Exception:
            pass
        sent += 1
        await asyncio.sleep(interval)
    return sent


async def gradual_hammer(session, url, path, peak_rps, duration):
    """
    Gradual ramp-up, hold, ramp-down profile for ML training data.

    Timeline (example with duration=240s):
      Phase 1 - RAMP UP   (40% of duration): RPS rises from 10% to 100% of peak
      Phase 2 - PEAK HOLD (40% of duration): RPS stays at 100% of peak
      Phase 3 - RAMP DOWN (20% of duration): RPS falls from 100% to 10% of peak

    This produces clean NORMAL -> PRE_FAILURE -> FAILURE -> RECOVERY label
    transitions in the CSV, which are exactly what ML classifiers need.
    """
    ramp_up_time   = duration * 0.40
    hold_time      = duration * 0.40
    ramp_down_time = duration * 0.20

    start          = time.monotonic()
    ramp_start_rps = max(peak_rps * 0.10, 1.0)

    sent = 0

    # Phase 1: RAMP UP
    phase_end = start + ramp_up_time
    print(f"[workload|gradual] Phase 1 - RAMP UP  ({ramp_up_time:.0f}s): {ramp_start_rps:.1f} -> {peak_rps:.1f} rps")
    while time.monotonic() < phase_end:
        elapsed     = time.monotonic() - start
        progress    = min(elapsed / ramp_up_time, 1.0)
        current_rps = ramp_start_rps + (peak_rps - ramp_start_rps) * progress
        interval    = 1.0 / max(current_rps, 0.1)
        try:
            async with session.get(url + path, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                await resp.read()
        except Exception:
            pass
        sent += 1
        await asyncio.sleep(interval)

    # Phase 2: PEAK HOLD
    hold_end = time.monotonic() + hold_time
    print(f"[workload|gradual] Phase 2 - PEAK HOLD ({hold_time:.0f}s): {peak_rps:.1f} rps")
    while time.monotonic() < hold_end:
        interval = 1.0 / max(peak_rps, 0.1)
        try:
            async with session.get(url + path, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                await resp.read()
        except Exception:
            pass
        sent += 1
        await asyncio.sleep(interval)

    # Phase 3: RAMP DOWN
    down_start = time.monotonic()
    down_end   = down_start + ramp_down_time
    print(f"[workload|gradual] Phase 3 - RAMP DOWN ({ramp_down_time:.0f}s): {peak_rps:.1f} -> {ramp_start_rps:.1f} rps")
    while time.monotonic() < down_end:
        elapsed     = time.monotonic() - down_start
        progress    = min(elapsed / ramp_down_time, 1.0)
        current_rps = peak_rps - (peak_rps - ramp_start_rps) * progress
        interval    = 1.0 / max(current_rps, 0.1)
        try:
            async with session.get(url + path, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                await resp.read()
        except Exception:
            pass
        sent += 1
        await asyncio.sleep(interval)

    return sent


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--level", choices=list(LEVELS), default="medium")
    p.add_argument("--rps", type=float, default=None, help="Total requests/sec across all services")
    p.add_argument("--duration", type=float, default=60, help="Seconds")
    p.add_argument("--path", default="/")
    p.add_argument(
        "--mode",
        choices=["instant", "gradual"],
        default="instant",
        help=(
            "instant: start at full RPS immediately (default). "
            "gradual: ramp from 10%% to 100%% of peak, hold, then ramp back down. "
            "Use gradual to generate NORMAL->PRE_FAILURE->FAILURE->RECOVERY sequences for ML training."
        ),
    )
    args = p.parse_args()

    total_rps = args.rps if args.rps else LEVELS[args.level]
    targets   = load_targets()
    if not targets:
        print("No enabled services found in services_config.json")
        return

    per_service = total_rps / len(targets)
    mode_label  = "GRADUAL (ramp->hold->down)" if args.mode == "gradual" else "INSTANT"
    print(
        f"[workload|{args.mode}] {total_rps} rps total -> {per_service:.1f} rps x {len(targets)} service(s) "
        f"for {args.duration}s  mode={mode_label}"
    )

    async with aiohttp.ClientSession() as session:
        if args.mode == "gradual":
            results = await asyncio.gather(*[
                gradual_hammer(session, t, args.path, per_service, args.duration)
                for t in targets
            ])
        else:
            results = await asyncio.gather(*[
                hammer(session, t, args.path, per_service, args.duration)
                for t in targets
            ])

    print(f"[workload|{args.mode}] done. requests sent per service: {results}")


if __name__ == "__main__":
    asyncio.run(main())