"""F2 spec (issue #329): one bounded re-ask after a reviewer evidence-accounting mismatch.

Observed (Batch 1, 2026-12-10, 3 of ~16 review dispatches): the Codex reviewer
returned a JSON verdict, but Common Flow HOLDed the review route with "review
result did not account for the exact supplied evidence" because its
inspected_evidence_refs had a typo'd dispatch file name or free text such as
"provided patch for ..." instead of the exact refs. HOLD is terminal, so the whole
packet was lost although the review content was fine.

Detection point today
    governance_tools/orchestrator_native_work.py:119 (_review) raises
    ValueError("review result did not account for the exact supplied evidence");
    _dispatch's acceptance_check turns it into a HOLD outcome whose reason is that
    text. The review branch of advance_delivery (governance_tools/
    orchestrator_delivery.py, the ``else`` after the implement branch, calling
    review_patch) copies outcome["reason"] into result["reason"] and stops.
    (orchestrator_status.py:656 "reviewer outcome does not satisfy the exact-target
    review contract" is the separate COMPLETED-but-not-accepted path.)

Specified behavior
    * When the review outcome fails ONLY the evidence-accounting check (reason is
      exactly the "did not account for the exact supplied evidence" class), the
      review branch re-asks the SAME reviewer route once via review_patch with the
      same target, patch, evidence_refs, evidence_text, tier/profile and
      excluded_sessions, and a task = original task + one short fixed sentence
      saying inspected_evidence_refs must list exactly these refs (the exact ref
      strings are listed). No raw reviewer output is echoed back.
    * Only when route["budget_remaining"] >= 2 * profile["estimated_cost"] (same
      rule as W06); otherwise no second request and the first reason is kept.
    * At most one extra review request. A second evidence-accounting failure HOLDs
      with the same reason as today.
    * No re-ask for: wrong target / missing verdict (key-set or binding failure),
      CHANGES_REQUESTED (a real verdict, not a failure), reviewer HOLD / other
      native failures, or any other contract failure.
    * The second review passes every existing check unchanged (exact target,
      evidence accounting, independence/excluded sessions); a re-ask never relaxes
      acceptance, and an ACCEPT on retry makes the review COMPLETED exactly as a
      first-time ACCEPT would.
    * The review receipt records {"review_evidence_retry": {"attempts": 2,
      "first_error": <fixed reason text>}} when a retry happened; absent otherwise.
"""
from __future__ import annotations

import json
import shutil

import pytest

from governance_tools import orchestrator_delivery as delivery
from governance_tools.orchestrator_native_work import _review
from governance_tools.orchestrator_packet import materialize_packet
from tests.test_orchestrator_delivery import (  # noqa: F401  (product is a fixture)
    advance, make_plan, native_completed, patch, product, route,
)

REASON = "review result did not account for the exact supplied evidence"
BOGUS = "provided patch for counter.txt (typo'd dispatch-fiel.json)"


def _plan_with_review_budget(product, budget):
    root, _, head = product
    routes = [route("implement", "implement_patch", "implementer", ["counter.txt"]),
              route("test", "test_candidate", "tester", [], ("implement", "implementer")),
              route("review", "review_candidate", "reviewer", [], ("test", "tester"))]
    routes[2]["budget_remaining"] = budget
    return materialize_packet(
        repo_root=root, output_dir=root / "memory" / "cfi-delivery", task_id="counter-improvement",
        requirement="Increase the product counter.", done="A verified increase has an independent review.",
        routes=routes, controller_thread_id="main-thread", controller_invocation_id="main-invocation",
        allowed_paths=("counter.txt",), allowed_profiles=("gpt-6.1-terra",), expected_head=head,
    )


def _payload(task_id, target, refs, **override):
    payload = {"task_id": task_id, "target": target, "verdict": "ACCEPT", "reason": "Reviewed the exact candidate",
               "inspected_evidence_refs": list(refs), "findings": []}
    payload.update(override)
    return payload


def _hold(reason):
    return {"status": "HOLD", "reason": reason, "audit": {}, "session_id": None, "transport": None}


def _run(product, monkeypatch, shapes, budget=None):
    """shapes: per review call, a callable (task_id, target, refs) -> payload dict or a prebuilt outcome."""
    plan = make_plan(product) if budget is None else _plan_with_review_budget(product, budget)
    git_exe = shutil.which("git")
    reviews = []

    def sandbox(_cwd, _git, command=None, *, scratch=None):
        return command if command is not None else [git_exe, "rev-parse", "HEAD"]

    def implement(*, task, allowed_paths, **kwargs):
        return native_completed("implementer-1", patch=patch(1, 2))

    def review(*, target, evidence_refs, task_id, **kwargs):
        reviews.append({"target": target, "evidence_refs": tuple(evidence_refs), "task_id": task_id, **kwargs})
        shape = shapes[min(len(reviews), len(shapes)) - 1]
        built = shape(task_id, target, tuple(evidence_refs))
        if "status" in built:
            return built
        try:  # the real acceptance check, exactly as review_patch's _dispatch applies it
            accepted = _review(built, task_id, target, tuple(evidence_refs))
        except ValueError as error:
            return _hold(str(error))
        return native_completed(f"independent-reviewer-{len(reviews)}", review=accepted)

    monkeypatch.setattr(delivery, "_sandbox", sandbox)
    monkeypatch.setattr(delivery, "request_patch", implement)
    monkeypatch.setattr(delivery, "review_patch", review)
    result = advance(product, plan)
    stages = {item["stage"]: item for item in result["advance"]["routes"]}
    return result, stages, reviews


def _receipt(product, result):
    attempt = next(item for item in result["advance"]["attempts"] if item["stage"] == "review")
    return json.loads((product[0] / attempt["evidence_ref"]).read_text(encoding="utf-8"))


def mismatch(task_id, target, refs):
    return _payload(task_id, target, [BOGUS])


def exact(task_id, target, refs):
    return _payload(task_id, target, refs)


def test_fixture_mismatch_reason_is_the_real_evidence_accounting_error(product, monkeypatch):
    # Fixture sanity: the fake reproduces today's HOLD with the observed reason and no retry exists yet.
    with_retry_absent = _run(product, monkeypatch, [exact])
    assert with_retry_absent[1]["review"]["status"] == "COMPLETED" and len(with_retry_absent[2]) == 1
    try:
        _review(mismatch("t", "a" * 64, ()), "t", "a" * 64, ("x",))
    except ValueError as error:
        assert str(error) == REASON
    else:
        raise AssertionError("mismatch must fail the evidence-accounting check")


def test_mismatch_then_exact_refs_completes_with_two_review_calls(product, monkeypatch):
    result, stages, reviews = _run(product, monkeypatch, [mismatch, exact])
    assert len(reviews) == 2, [r["task"][-200:] for r in reviews]
    assert stages["review"]["status"] == "COMPLETED" and result["review"]["candidate_for_commit"]
    first, second = reviews
    for key in ("target", "evidence_refs", "patch", "evidence_text", "tier", "profile", "excluded_sessions"):
        assert second[key] == first[key], key
    receipt = _receipt(product, result)
    assert receipt["review_evidence_retry"] == {"attempts": 2, "first_error": REASON}


def test_retry_prompt_lists_exact_refs_and_never_echoes_reviewer_output(product, monkeypatch):
    _, _, reviews = _run(product, monkeypatch, [mismatch, exact])
    first, second = reviews
    assert len(reviews) == 2 and second["task"].startswith(first["task"])
    added = second["task"][len(first["task"]):]
    assert "inspected_evidence_refs" in added and len(added) < 1200
    for ref in first["evidence_refs"]:
        assert ref in added
    assert BOGUS not in second["task"] and "dispatch-fiel" not in second["task"]


def test_two_evidence_mismatches_hold_after_exactly_two_requests(product, monkeypatch):
    result, stages, reviews = _run(product, monkeypatch, [mismatch, mismatch])
    assert len(reviews) == 2
    assert stages["review"]["status"] == "HOLD" and REASON in stages["review"]["reason"]
    assert not result["review"].get("candidate_for_commit")
    assert _receipt(product, result)["review_evidence_retry"]["attempts"] == 2


def test_exhausted_budget_blocks_the_review_retry(product, monkeypatch):
    result, stages, reviews = _run(product, monkeypatch, [mismatch, exact], budget=1)
    assert len(reviews) == 1 and stages["review"]["status"] == "HOLD"
    assert REASON in stages["review"]["reason"]
    assert "review_evidence_retry" not in _receipt(product, result)


def test_sufficient_budget_allows_the_review_retry(product, monkeypatch):
    _, stages, reviews = _run(product, monkeypatch, [mismatch, exact], budget=2)
    assert len(reviews) == 2 and stages["review"]["status"] == "COMPLETED"


def test_changes_requested_is_a_verdict_not_a_failure_and_is_not_retried(product, monkeypatch):
    def changes(task_id, target, refs):
        return _payload(task_id, target, refs, verdict="CHANGES_REQUESTED", reason="needs work", findings=[
            {"severity": "P2", "file": "counter.txt", "issue": "bad", "recommendation": "fix"}])
    result, _, reviews = _run(product, monkeypatch, [changes, exact])
    assert len(reviews) == 1
    assert "review_evidence_retry" not in _receipt(product, result)
    assert not result["review"].get("candidate_for_commit")


def test_wrong_target_is_not_retried(product, monkeypatch):
    def wrong_target(task_id, target, refs):
        return _payload(task_id, "b" * 64, refs)
    result, stages, reviews = _run(product, monkeypatch, [wrong_target, exact])
    assert len(reviews) == 1 and stages["review"]["status"] == "HOLD"
    assert "review_evidence_retry" not in _receipt(product, result)


def test_missing_verdict_is_not_retried(product, monkeypatch):
    def no_verdict(task_id, target, refs):
        payload = _payload(task_id, target, refs)
        del payload["verdict"]
        return payload
    result, stages, reviews = _run(product, monkeypatch, [no_verdict, exact])
    assert len(reviews) == 1 and stages["review"]["status"] == "HOLD"
    assert "review_evidence_retry" not in _receipt(product, result)


def test_other_native_hold_is_not_retried(product, monkeypatch):
    other = lambda *_: _hold("native role outcome is unverified")  # noqa: E731
    result, stages, reviews = _run(product, monkeypatch, [other, exact])
    assert len(reviews) == 1 and stages["review"]["status"] == "HOLD"
    assert "review_evidence_retry" not in _receipt(product, result)


def test_first_time_accept_has_no_retry_field(product, monkeypatch):
    result, _, reviews = _run(product, monkeypatch, [exact])
    assert len(reviews) == 1 and "review_evidence_retry" not in _receipt(product, result)


# Codex review P1 on #483: _review checks evidence accounting before the verdict, so a
# rejecting review with mistyped refs produced the same HOLD reason and was re-asked away.
def _changes_with_bogus_refs(task_id, target, refs):
    return _payload(task_id, target, [BOGUS], verdict="CHANGES_REQUESTED", reason="real defect", findings=[
        {"severity": "P1", "file": "counter.txt", "issue": "wrong value", "recommendation": "fix it"}])


def _accept_with_p1_and_bogus_refs(task_id, target, refs):
    return _payload(task_id, target, [BOGUS], findings=[
        {"severity": "P1", "file": "counter.txt", "issue": "wrong value", "recommendation": "fix it"}])


def _blocked_with_bogus_refs(task_id, target, refs):
    return _payload(task_id, target, [BOGUS], verdict="BLOCKED", reason="cannot review")


@pytest.mark.parametrize("first", [_changes_with_bogus_refs, _accept_with_p1_and_bogus_refs,
                                   _blocked_with_bogus_refs])
def test_rejecting_review_with_mistyped_refs_is_not_retried(product, monkeypatch, first):
    result, stages, reviews = _run(product, monkeypatch, [first, exact])
    assert len(reviews) == 1
    assert stages["review"]["status"] == "HOLD"
    assert not result["review"].get("candidate_for_commit")
    assert "review_evidence_retry" not in _receipt(product, result)


def test_only_a_clean_accept_keeps_the_retryable_reason():
    target = "a" * 64
    for shape in (_changes_with_bogus_refs, _accept_with_p1_and_bogus_refs, _blocked_with_bogus_refs):
        try:
            _review(shape("t", target, ()), "t", target, ("x",))
        except ValueError as error:
            assert REASON in str(error) and str(error) != REASON, shape.__name__
        else:
            raise AssertionError(shape.__name__)
    clean_p2 = _payload("t", target, [BOGUS], findings=[
        {"severity": "P2", "file": "f", "issue": "minor", "recommendation": "later"}])
    try:
        _review(clean_p2, "t", target, ("x",))
    except ValueError as error:
        assert str(error) == REASON
