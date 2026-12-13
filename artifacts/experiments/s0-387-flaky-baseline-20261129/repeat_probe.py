"""Repeat-run probe for the pre-existing flakiness in tests/test_memory_freshness_guard.py.

Run from a repository root checked out at the commit under test:
    python artifacts/experiments/s0-387-flaky-baseline-20261129/repeat_probe.py [runs]

Exits 0 only if every run passed, so a non-zero exit means the file is not
reliably green at that commit on that host. Prints the per-run outcome, the
names of the individual tests that failed, and the HEAD it ran against.
"""
import collections
import re
import subprocess
import sys

RUNS = int(sys.argv[1]) if len(sys.argv) > 1 else 12
TARGET = "tests/test_memory_freshness_guard.py"

passes = 0
failures = 0
failed_tests: collections.Counter = collections.Counter()

for attempt in range(1, RUNS + 1):
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", TARGET, "--tb=no", "-rf"],
        capture_output=True,
        text=True,
    )
    ok = completed.returncode == 0
    passes += ok
    failures += not ok
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    tail = lines[-1] if lines else ""
    named = re.findall(r"^FAILED\s+\S+::(\S+)", completed.stdout, flags=re.MULTILINE)
    failed_tests.update(named)
    suffix = f" failed={','.join(named)}" if named else ""
    print(f"run {attempt}: {'PASS' if ok else 'FAIL'} ({tail}){suffix}")

head = subprocess.run(
    ["git", "rev-parse", "HEAD"], capture_output=True, text=True
).stdout.strip()
print(f"target={TARGET}")
print(f"HEAD={head}")
print(f"python={sys.version.split()[0]} platform={sys.platform}")
print(f"pass={passes} fail={failures} of {RUNS}")
for name, count in sorted(failed_tests.items()):
    print(f"flaky_test={name} failed_in={count}/{RUNS}")
sys.exit(0 if failures == 0 else 1)
