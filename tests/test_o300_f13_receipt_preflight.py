import hashlib
import json
import os

import pytest

from governance_tools import gate_policy, test_result_ingestor
from scripts import o300_f13_receipt_preflight as preflight


@pytest.fixture
def receipt(tmp_path):
    policy = tmp_path / "governance/gate_policy.yaml"
    policy.parent.mkdir()
    policy.write_text("fail_mode: strict\nartifact_stale_seconds: 120\n", encoding="utf-8")
    path = tmp_path / "artifacts/runtime/test-results/latest.json"
    path.parent.mkdir(parents=True)
    return path


def write_result(path, count=1):
    data = test_result_ingestor.ingest_junit_xml(f'<testsuite tests="{count}" failures="0"/>')
    path.write_text(json.dumps(data), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def invoke(root, digest):
    return preflight.main(["--consumer-root", str(root), "--expect-sha256", digest])


def test_stale_holds_then_new_receipt_can_proceed(tmp_path, receipt, monkeypatch, capsys):
    digest = write_result(receipt)
    original = receipt.stat().st_mtime
    monkeypatch.setattr(gate_policy.time, "time", lambda: original + 120)
    assert invoke(tmp_path, digest.upper()) == 0  # Inclusive configured boundary.
    monkeypatch.setattr(gate_policy.time, "time", lambda: original + 121)
    assert invoke(tmp_path, digest) == 1
    assert "stale receipt" in capsys.readouterr().out
    # The ordinary strict decision on the very same file is still advisory.
    policy = gate_policy.load_policy(project_root=tmp_path)
    ordinary = gate_policy.evaluate_gate(gate_policy.classify_artifact(receipt, policy), policy)
    assert not ordinary.blocked and ordinary.warnings
    assert receipt.stat().st_mtime == original
    assert hashlib.sha256(receipt.read_bytes()).hexdigest() == digest

    fresh_digest = write_result(receipt, count=2)
    os.utime(receipt, (original + 122, original + 122))
    monkeypatch.setattr(gate_policy.time, "time", lambda: original + 123)
    assert invoke(tmp_path, digest) == 1
    assert invoke(tmp_path, fresh_digest) == 0


def test_missing_receipt_holds(tmp_path, receipt):
    assert not receipt.exists()
    assert invoke(tmp_path, "0" * 64) == 1


@pytest.mark.parametrize("changes", [
    {"summary": None},
    {"summary": {"passed": 0, "failed": 0}},
    {"summary": {"passed": 1, "failed": 1}},
    {"failure_disposition": []},
    {"failure_disposition": {"by_action": {"production_fix_required": 1}}},
    {"errors": ["parse failed"]},
])
def test_ineligible_contents_hold(tmp_path, receipt, changes):
    write_result(receipt)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data.update(changes)
    receipt.write_text(json.dumps(data), encoding="utf-8")
    assert invoke(tmp_path, hashlib.sha256(receipt.read_bytes()).hexdigest()) == 1


def test_missing_disposition_holds(tmp_path, receipt):
    write_result(receipt)
    data = json.loads(receipt.read_text(encoding="utf-8"))
    del data["failure_disposition"]
    receipt.write_text(json.dumps(data), encoding="utf-8")
    assert invoke(tmp_path, hashlib.sha256(receipt.read_bytes()).hexdigest()) == 1


@pytest.mark.parametrize("policy", ["artifact_stale_seconds: 0", "["])
def test_unavailable_freshness_policy_holds(tmp_path, receipt, policy):
    digest = write_result(receipt)
    (tmp_path / "governance/gate_policy.yaml").write_text(policy, encoding="utf-8")
    assert invoke(tmp_path, digest) == 1


@pytest.mark.parametrize("replacement_count", [2, 10])
def test_receipt_replaced_during_check_holds(tmp_path, receipt, monkeypatch, replacement_count):
    digest = write_result(receipt)
    original_stat = receipt.stat()
    read_summary = preflight.quick_closeout._test_evidence

    def replace_then_read(snapshot):
        write_result(receipt, count=replacement_count)
        os.utime(receipt, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
        if replacement_count == 2:
            assert receipt.stat().st_size == original_stat.st_size
        summary, warnings, errors = read_summary(snapshot)
        assert summary["passed"] == 1
        return summary, warnings, errors

    monkeypatch.setattr(preflight.quick_closeout, "_test_evidence", replace_then_read)
    assert invoke(tmp_path, digest) == 1
