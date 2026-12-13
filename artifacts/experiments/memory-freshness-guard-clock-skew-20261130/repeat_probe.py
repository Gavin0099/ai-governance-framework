"""Repeat probe for the memory_freshness_guard clock-skew flake.

Pre-fix baseline on this host at c2bf2554: 9 of 12 run-level failures, matching the
figure recorded in PLAN.md for one of the two Windows hosts. This probe reruns the
same file so the post-fix rate is measured rather than asserted.

It also samples the skew directly, because that is what makes the diagnosis checkable:
a negative age means the file's mtime reads later than a `now` sampled after the write.

Run from the framework root:
    python -I artifacts/experiments/memory-freshness-guard-clock-skew-20261130/repeat_probe.py
Exits non-zero if any run fails.
"""
from __future__ import annotations

import platform
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

RUNS = 30
SAMPLES = 400


def sample_skew() -> tuple[int, float]:
    negatives = 0
    worst = 0.0
    for _ in range(SAMPLES):
        with tempfile.TemporaryDirectory() as directory:
            probe = Path(directory) / "f.md"
            probe.write_text("memory\n", encoding="utf-8")
            now = datetime.now(timezone.utc)
            mtime = datetime.fromtimestamp(probe.stat().st_mtime, tz=timezone.utc)
            delta = (now - mtime).total_seconds()
            if delta < 0:
                negatives += 1
                worst = min(worst, delta)
    return negatives, worst


def main() -> int:
    print(f"python={sys.version.split()[0]} platform={platform.platform()}")
    negatives, worst = sample_skew()
    print(f"skew samples={SAMPLES} negative_age_observations={negatives} "
          f"worst_now_minus_mtime={worst:.6f}s")

    failures = 0
    for attempt in range(1, RUNS + 1):
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "tests/test_memory_freshness_guard.py", "-q"],
            capture_output=True, text=True,
        )
        tail = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "<no output>"
        if result.returncode != 0:
            failures += 1
        print(f"run {attempt:2d}: {'pass' if result.returncode == 0 else 'FAIL'}  {tail}")
    print(f"runs={RUNS} failures={failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
