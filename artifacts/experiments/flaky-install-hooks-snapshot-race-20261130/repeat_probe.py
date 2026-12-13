"""15 consecutive runs of the previously flaky test, so the repeat count is evidenced
rather than asserted. Weak evidence by construction: the original failed rarely, so
this cannot show the race is gone. The deterministic reproductions carry that claim."""
import platform
import subprocess
import sys

TEST = ("tests/test_install_hooks_shell.py::"
        "test_shell_refuses_unexpected_composition_before_any_write")

print(f"python={sys.version.split()[0]} platform={platform.platform()}")
failures = 0
for attempt in range(1, 16):
    result = subprocess.run([sys.executable, "-m", "pytest", TEST, "-q"],
                            capture_output=True, text=True)
    tail = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "<no output>"
    status = "pass" if result.returncode == 0 else "FAIL"
    if result.returncode != 0:
        failures += 1
    print(f"run {attempt:2d}: {status}  {tail}")
print(f"runs=15 failures={failures}")
sys.exit(1 if failures else 0)
