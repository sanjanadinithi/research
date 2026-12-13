"""
Queue-Aware CPU Spike Analyzer — Live Data Collection Launcher
---------------------------------------------------------------------
Runs only the live telemetry collector. Stop collection before running
queue_analyzer.py to perform offline feature processing and target labeling.

Usage:
  python run_pipeline.py
"""

import subprocess
import sys
import os

def main():
    print("=" * 70)
    print("    STARTING QUEUE-AWARE LIVE DATA COLLECTION")
    print("=" * 70)
    print("Starting Live Experiment Engine (realtime_experiment.py)...")
    print("-" * 70)
    print("Press Ctrl+C to stop collection. Run queue_analyzer.py separately after collection.\n")

    script_dir = os.path.dirname(os.path.abspath(__file__))
    exp_script = os.path.join(script_dir, "realtime_experiment.py")
    collector = subprocess.Popen([sys.executable, exp_script])

    try:
        collector.wait()
    except KeyboardInterrupt:
        print("\n[*] Stopping live data collection...")
    finally:
        if collector.poll() is None:
            collector.terminate()
            try:
                collector.wait(timeout=3)
            except subprocess.TimeoutExpired:
                collector.kill()
                collector.wait()
        print("[+] Live data collection stopped.")

if __name__ == "__main__":
    main()
