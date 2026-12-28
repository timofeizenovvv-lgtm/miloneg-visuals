#!/usr/bin/env python3
"""Windows integration smoke test: change and restore a disposable child process mask."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import process_affinity


def main():
    if os.name != "nt":
        print("SKIP: Windows process APIs are unavailable on this platform.")
        return 0
    topology = process_affinity.get_cpu_topology()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(25)"])
    try:
        original = process_affinity.read_process_affinity(child.pid)
        group = int(original["group"])
        available = int(original["system_mask"])
        candidates = [cpu for cpu in topology
                      if int(cpu["group"]) == group and available & (1 << int(cpu["bit"]))]
        if not candidates:
            raise RuntimeError("No available logical CPU found for the child process.")
        cpu = candidates[0]
        mask = 1 << int(cpu["bit"])
        ok, message, saved = process_affinity.apply_process_affinity(
            child.pid, group, mask, [int(cpu["cpu_id"])])
        if not ok or not saved:
            raise RuntimeError("Could not apply child process affinity: " + message)
        actual = process_affinity.read_process_affinity(child.pid)
        if actual["group"] != group or actual["mask"] != mask:
            raise RuntimeError(f"Affinity read-back mismatch: {actual}")
        restored, restore_message = process_affinity.restore_process_affinity(child.pid, saved)
        if not restored:
            raise RuntimeError("Could not restore child process affinity: " + restore_message)
        final = process_affinity.read_process_affinity(child.pid)
        if final["group"] != saved["group"] or final["mask"] != saved["mask"]:
            raise RuntimeError(f"Restored process mask does not match the original: {final}")
        print("WINDOWS AFFINITY SMOKE TEST PASSED")
        print(f"CPU Set / process affinity applied and verified on PID {child.pid}; original mask restored.")
        return 0
    finally:
        try:
            child.terminate()
            child.wait(timeout=5)
        except Exception:
            try:
                child.kill()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
