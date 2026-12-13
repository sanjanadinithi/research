"""
CPU spike injector -- triggers the sidecar /spike endpoint on enabled services.

Usage:
    python spike_injector.py --duration 60
    python spike_injector.py --duration 180 --service service-go
    python spike_injector.py --duration 30 --all

    # Gradual mode (for ML training data -- escalating spike intensity)
    python spike_injector.py --duration 180 --mode gradual
    python spike_injector.py --duration 120 --service service-go --mode gradual --steps 4

Modes:
  instant (default) -- one full-duration spike immediately
  gradual            -- sends escalating spikes of increasing duration
                        to model realistic overload buildup. Produces
                        ONSET -> PEAK -> RECOVERY transitions for ML training.
"""

import argparse
import asyncio
import json
import os

import aiohttp

CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "services_config.json",
)


def load_services():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return [
        s for s in cfg.get("services", [])
        if s.get("enabled", True) and s.get("base_url", "").startswith("http")
    ]


async def trigger(session, svc, duration):
    """Fire a single /spike request of the given duration."""
    url = f"{svc['base_url'].rstrip('/')}/spike?duration={duration}"
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=duration + 30)) as resp:
            body = await resp.text()
            print(f"[spike] {svc['name']}: HTTP {resp.status} {body[:120]}")
    except Exception as e:
        print(f"[spike] {svc['name']}: ERROR {e}")


async def gradual_trigger(session, services, total_duration, steps):
    """
    Gradual escalating spike for ML training data.

    Divides total_duration into `steps` phases of increasing spike length:
      Step 1:  spike = total_duration * (1/steps)   [ONSET]
      Step 2:  spike = total_duration * (2/steps)   [PRE_FAILURE]
      ...
      Step N:  spike = total_duration               [FAILURE PEAK]

    Then waits for natural RECOVERY between each step.
    The cool-down between steps is 20%% of the step spike length
    so the service partially recovers before the next hit.

    This generates rich NORMAL -> ONSET -> PRE_FAILURE -> FAILURE -> RECOVERY
    rows in the CSV, giving the ML model distinct labels across the whole curve.
    """
    print(
        f"[spike|gradual] Starting {steps}-step gradual spike over {total_duration}s total "
        f"across {len(services)} service(s)"
    )

    for step in range(1, steps + 1):
        # Spike duration grows with each step
        spike_dur = round(total_duration * (step / steps), 1)
        cooldown  = max(5.0, spike_dur * 0.20)

        print(
            f"[spike|gradual] Step {step}/{steps}: spike={spike_dur}s  "
            f"(cooldown={cooldown:.0f}s before next step)"
        )

        # Fire all services concurrently for this step
        await asyncio.gather(*[trigger(session, svc, spike_dur) for svc in services])

        if step < steps:
            print(f"[spike|gradual] Cooling down {cooldown:.0f}s ...")
            await asyncio.sleep(cooldown)

    print("[spike|gradual] All steps complete.")


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--duration", type=float, default=60)
    p.add_argument("--service", default=None, help="Only this service name")
    p.add_argument("--all", action="store_true", help="Spike all enabled services")
    p.add_argument(
        "--mode",
        choices=["instant", "gradual"],
        default="instant",
        help=(
            "instant: fire one full-length spike immediately (default). "
            "gradual: send escalating spikes of growing duration so the ML model "
            "sees clean ONSET->FAILURE->RECOVERY transitions."
        ),
    )
    p.add_argument(
        "--steps",
        type=int,
        default=4,
        help="Number of escalation steps in gradual mode (default: 4).",
    )
    args = p.parse_args()

    services = load_services()
    if args.service:
        services = [s for s in services if s["name"].strip() == args.service]
    if not services:
        print("No matching enabled services.")
        return

    async with aiohttp.ClientSession() as session:
        if args.mode == "gradual":
            await gradual_trigger(session, services, args.duration, args.steps)
        else:
            await asyncio.gather(*[trigger(session, s, args.duration) for s in services])


if __name__ == "__main__":
    asyncio.run(main())