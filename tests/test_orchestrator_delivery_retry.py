from __future__ import annotations

import json
import sys

from governance_tools import orchestrator_delivery as delivery
from tests.test_orchestrator_delivery import (  # noqa: F401  (product is a fixture)
    _scratch_cleanup, accept_review, advance, make_plan, native_completed, patch, product,
)


def test_unqualified_test_outcome_is_retried_once_on_the_same_candidate(product, monkeypatch):
    # A sandbox or host hiccup must not discard a verified patch: the deterministic
    # test is rerun once against the unchanged candidate, with no new model call.
    root, candidate, _ = product
    plan = make_plan(product)
    launches = []
    test_runs = []

    def sandbox(_cwd, git_exe, command=None, **_kwargs):
        if command is None:
            return [git_exe, "rev-parse", "HEAD"]
        if _scratch_cleanup(command):
            return command
        test_runs.append(command)
        if len(test_runs) == 1:
            return [sys.executable, "-c", "raise PermissionError('transient sandbox denial')"]
        return command

    def implement(*, allowed_paths, **_kwargs):
        launches.append("implement")
        return native_completed("implementer", patch=patch(1, 2))

    def review(*, target, patch, evidence_refs, evidence_text, task_id, **_kwargs):
        assert json.loads(evidence_text[evidence_refs[0]])["summary"]["passed"] == 1
        launches.append("review")
        return accept_review("independent-reviewer", task_id, target, evidence_refs)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan)
    outcomes = {item["stage"]: item["status"] for item in result["advance"]["routes"]}
    assert outcomes["test"] == "COMPLETED" and outcomes["review"] == "COMPLETED", outcomes
    assert launches == ["implement", "review"] and len(test_runs) == 2
    assert result["review"]["candidate_for_commit"]
    assert (candidate / "counter.txt").read_bytes() == b"2\n"
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "test")
    receipt = json.loads((root / attempt["evidence_ref"]).read_text(encoding="utf-8"))
    assert receipt["checks"]["status"] == "COMPLETED"
    assert len(receipt["unqualified_test_runs"]) == 1
    assert receipt["unqualified_test_runs"][0]["status"] != "COMPLETED"
    assert advance(product, plan) == result


def _run_with_test_commands(product, monkeypatch, commands, diff):
    plan = make_plan(product)
    runs, scratches, launches = [], [], []

    def sandbox(_cwd, git_exe, command=None, scratch=None, **_kwargs):
        if command is None:
            return [git_exe, "rev-parse", "HEAD"]
        if _scratch_cleanup(command):
            return command
        runs.append(command)
        scratches.append(scratch)
        return commands[len(runs) - 1] or command

    def implement(**_kwargs):
        launches.append("implement")
        return native_completed("implementer", patch=diff)

    def review(**_kwargs):
        raise AssertionError("no candidate may reach review")

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan)
    outcomes = {item["stage"]: item["status"] for item in result["advance"]["routes"]}
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "test")
    receipt = json.loads((product[0] / attempt["evidence_ref"]).read_text(encoding="utf-8"))
    assert launches == ["implement"]
    return outcomes, attempt, receipt, runs, scratches


def test_retry_that_reaches_a_product_failure_keeps_its_qualified_failure(product, monkeypatch):
    denial = [sys.executable, "-c", "raise PermissionError('transient sandbox denial')"]
    outcomes, attempt, receipt, runs, scratches = _run_with_test_commands(
        product, monkeypatch, [denial, None], patch(1, 0))
    assert outcomes["test"] == "FAILED" and attempt["failure_kind"] == "product_test_failure"
    assert len(runs) == 2 and len(set(scratches)) == 2 and not any(path.exists() for path in scratches)
    assert receipt["product_test_failure"]["failed_tests"] == ["test_counter.py::test_counter_increases"]
    assert len(receipt["unqualified_test_runs"]) == 1 and receipt["test_scratch_removed"] is True


def test_candidate_drift_holds_without_retry_and_keeps_the_test_audit(product, monkeypatch):
    target = (product[1] / "counter.txt").as_posix()
    drift = [sys.executable, "-c", f"open({target!r}, 'w').write('9'); raise SystemExit(3)"]
    outcomes, attempt, receipt, runs, _ = _run_with_test_commands(
        product, monkeypatch, [drift, None], patch(1, 2))
    assert outcomes["test"] == "HOLD" and attempt["reason"] == "test altered the candidate worktree"
    assert len(runs) == 1 and "unqualified_test_runs" not in receipt
    assert receipt["checks"]["status"] != "COMPLETED"


def test_retry_that_raises_after_altering_the_candidate_is_held_as_drift(product, monkeypatch):
    original = delivery._run_t0
    calls = []

    def run_t0(cwd, command, *args, **kwargs):
        if _scratch_cleanup(command) or kwargs.get("timeout") == 15:
            return original(cwd, command, *args, **kwargs)
        calls.append(command)
        if len(calls) == 2:
            (product[1] / "counter.txt").write_bytes(b"9\n")
            raise OSError("sandbox host lost during retry")
        return original(cwd, command, *args, **kwargs)

    monkeypatch.setattr(delivery, "_run_t0", run_t0)
    denial = [sys.executable, "-c", "raise PermissionError('transient sandbox denial')"]
    outcomes, attempt, receipt, runs, scratches = _run_with_test_commands(
        product, monkeypatch, [denial, None], patch(1, 2))
    assert outcomes["test"] == "HOLD" and attempt["reason"] == "test altered the candidate worktree"
    assert len(calls) == 2 and len(receipt["unqualified_test_runs"]) == 1
    assert not any(path.exists() for path in scratches)
