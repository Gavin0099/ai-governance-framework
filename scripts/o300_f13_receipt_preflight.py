"""Check the original normalized test receipt before submitting F13 evidence.

Run with python -m scripts.o300_f13_receipt_preflight from the Framework root.
The Consumer policy classifies the original file's mtime. The independent
test-run digest binds its content. Other F13 candidate checks follow this step.
"""
import argparse
import hashlib
from pathlib import Path
import stat

from governance_tools import gate_policy, quick_closeout, shared_closeout_ownership


def check_receipt(consumer: Path, expected_sha256: str) -> str:
    root = consumer.resolve(strict=True)
    path = shared_closeout_ownership._path(root, quick_closeout._LATEST)
    policy = gate_policy.load_policy(project_root=root)
    if policy.policy_load_error or policy.artifact_stale_seconds <= 0:
        raise ValueError("receipt freshness cannot be established from the active policy")

    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError("expected a regular normalized test receipt")
    artifact = gate_policy.classify_artifact(path, policy)
    if artifact.state == gate_policy.ARTIFACT_STATE_STALE:
        raise ValueError("stale receipt: run the applicable tests and submit their new receipt")
    if artifact.state != gate_policy.ARTIFACT_STATE_OK or not artifact.failure_disposition_key_present:
        raise ValueError("missing or malformed normalized test receipt")

    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != expected_sha256.lower():
        raise ValueError("receipt SHA-256 differs from the test evidence being submitted")
    decision = gate_policy.evaluate_gate(artifact, policy)
    if decision.blocked:
        raise ValueError(" ".join(decision.errors))
    summary, _, errors = quick_closeout._test_evidence(path)
    if not summary["passed"] or summary["failed"]:
        raise ValueError("a passing test receipt without failures is required")
    if any(not quick_closeout._COVERAGE_ERROR.fullmatch(error) for error in errors):
        raise ValueError("test receipt contains an ingestion error")

    # The classifier and content reader opened the file separately.
    after = path.stat()
    if (before.st_ino != after.st_ino or before.st_dev != after.st_dev
            or before.st_mtime_ns != after.st_mtime_ns or before.st_size != after.st_size):
        raise ValueError("receipt changed during preflight")
    return digest


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--consumer-root", type=Path, required=True)
    parser.add_argument("--expect-sha256", required=True, help="digest recorded with the original test run")
    args = parser.parse_args(argv)
    try:
        digest = check_receipt(args.consumer_root, args.expect_sha256)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as exc:
        print(f"F13 HOLD: {exc}")
        return 1
    print(f"F13 receipt preflight passed: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
