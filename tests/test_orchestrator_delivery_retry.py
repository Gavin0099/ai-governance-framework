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
