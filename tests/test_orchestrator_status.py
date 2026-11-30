from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
TARGET = "b" * 40
START, ACK, END, NOW = [f"2026-11-30T10:{minute}:00Z" for minute in ("00", "01", "05", "10")]


def profile(name, cost, **changes):
    return {
        "id": name, "model": name, "effort": "high", "provider": "openai",
        "allowed": True, "available": True, "tier": "T2", "estimated_cost": cost,
        **changes,
    }


def failed(number, **changes):
    return {
        "profile": "primary", "failure_class": "capability_mismatch",
        "failure_id": "missed-required-boundary", "invocation_id": f"try-{number}",
        "evidence_ref": f"validation-{number}", **changes,
    }


@pytest.fixture
def run(tmp_path):
    route = {
        "stage": "review", "role": "reviewer", "provider": "openai",
        "tier": "T2", "budget_remaining": 8, "authorized_fallback": "fallback",
        "candidates": [
            profile("primary", 5), profile("fallback", 8, tier="T3"),
            profile("not-permitted", 0, allowed=False),
            profile("unknown-availability", 0, available="UNKNOWN"),
            profile("other-provider", 0, provider="anthropic"),
            profile("too-expensive", 9), profile("insufficient", 0, tier="T1"),
            profile("unknown-tier", 0, tier="UNKNOWN"),
            profile("unknown-cost", None),
        ],
    }
    invocation = {"dispatch_id": "dispatch-1", "parent_id": "main"}
    review = {
        **invocation, "stage": "review", "role": "reviewer", "thread_id": "child",
        "turn_id": "child-turn", "platform": "codex_app_server", "started_at": START,
        "requested_model": "requested", "requested_effort": "max",
        "fresh_context": True, "target": TARGET,
        "ack": {**invocation, "thread_id": "child", "observed_at": ACK, "evidence_ref": "dispatch-tool"},
        "result": {
            **invocation, "source_thread_id": "child", "observed_at": END,
            "evidence_ref": "poll-tool", "target": TARGET,
            "inspected_evidence_refs": ["exact-diff", "test-receipt"], "verdict": "ACCEPT",
        },
    }
    state = {
        "task_id": "task", "as_of": NOW,
        "main": {"thread_id": "main", "invocation_id": "main-1", "started_at": START},
        "dispatches": [review],
    }
    native = {
        "task_id": "task", "platform": "codex_app_server", "invocation_id": "dispatch-1",
        "role": "reviewer", "parent_id": "main", "observed_at": ACK,
        "evidence_ref": "native-capture",
        "event": {
            "method": "model/rerouted", "params": {
                "threadId": "child", "turnId": "child-turn",
                "fromModel": "requested", "toModel": "server-reported",
            },
        },
    }

    def write(path, section, payload, preamble=""):
        fence = chr(96) * 3
        path.write_text(
            f"{preamble}## {section}\n\n{fence}json\n{json.dumps(payload)}\n{fence}\n",
            encoding="utf-8",
        )

    def invoke(events=None, approve=False, changed_digest=False):
        packet_path = tmp_path / "task.md"
        packet = {
            "run_state": "run-state.md", "routes": [route],
            "review": {"target": TARGET, "evidence_refs": ["exact-diff", "test-receipt"]},
        }
        write(packet_path, "routing", packet,
              "# Task Packet\n\n## identity\n\n- task_id: task\n\n")
        write(tmp_path / "run-state.md", "routing observations", state)
        args = [sys.executable, "-m", "governance_tools.orchestrator_status", "--task-packet", str(packet_path)]
        if events is not None:
            path = tmp_path / "native.json"
            payload = json.dumps(events).encode()
            path.write_bytes(payload)
            args += ["--native-events", str(path)]
            if approve:
                digest = "0" * 64 if changed_digest else hashlib.sha256(payload).hexdigest()
                args += ["--approved-native-sha256", digest,
                         "--approved-native-provenance", "independently checked fixture transport"]
        return subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)

    return invoke, route, state, review, native


def status(invoke, **kwargs):
    process = invoke(**kwargs)
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def test_normal_packet_and_linked_state_progress_from_ack_to_review_candidate(run):
    invoke, _, _, review, _ = run
    reply = review.pop("result")
    pending = status(invoke)
    assert pending["dispatches"][0]["acknowledged"] is True
    assert pending["dispatches"][0]["result_received"] is False
    assert pending["review"]["status"] == "PENDING"
    assert pending["routes"][0]["profile"]["id"] == "primary"
    review["result"] = reply
    accepted = status(invoke)
    assert accepted["dispatches"][0]["requested_effort"] == "max"
    assert accepted["dispatches"][0]["effective_effort"] == "UNKNOWN"
    assert accepted["review"]["decision"] == "ACCEPT_FOR_COMMIT"
    assert accepted["commit_authorized"] is False
    assert accepted["push_authorized"] is False


@pytest.mark.parametrize(
    "verdict,decision",
    [("pass", "ACCEPT_FOR_COMMIT"), ("changes requested", "CHANGES_REQUESTED"), ("blocked", "BLOCKED"),
     ("ACCEPT", "ACCEPT_FOR_COMMIT"), ("CHANGES_REQUESTED", "CHANGES_REQUESTED"), ("BLOCKED", "BLOCKED")],
)
def test_review_report_and_review_packet_verdicts_reach_same_decisions(run, verdict, decision):
    invoke, _, _, review, _ = run
    review["result"].update(verdict=verdict, reason="Receipt could not be opened.")
    result = status(invoke)["review"]
    assert result["status"] == "RECEIVED"
    assert result["decision"] == decision
    assert result["candidate_for_commit"] is (decision == "ACCEPT_FOR_COMMIT")
    if decision == "BLOCKED":
        assert result["reason"] == "Receipt could not be opened."


@pytest.mark.parametrize("verdict", ["approved", ["pass"], {"verdict": "pass"}, None])
def test_malformed_review_report_verdicts_remain_unverified(run, verdict):
    invoke, _, _, review, _ = run
    review["result"]["verdict"] = verdict
    result = status(invoke)["review"]
    assert result["status"] == "UNVERIFIED"
    assert result["candidate_for_commit"] is False


def test_report_pass_still_requires_exact_target_and_blocked_legacy_has_a_reason(run):
    invoke, _, _, review, _ = run
    review["result"].update(verdict="pass", target="c" * 40)
    assert status(invoke)["review"]["status"] == "UNVERIFIED"
    review["result"].update(verdict="BLOCKED", target=TARGET)
    result = status(invoke)["review"]
    assert result["decision"] == "BLOCKED"
    assert result["reason"] == "Reviewer reported a blocker."


@pytest.mark.parametrize("problem", [
    "wrong-target", "missing-evidence", "old-reply", "wrong-sender", "author", "before-main",
    "orphan", "same-ref", "mutable-state-target", "substring-evidence",
])
def test_reviewer_cannot_upgrade_invalid_evidence(run, problem):
    invoke, _, state, review, _ = run
    reply = review["result"]
    if problem == "wrong-target":
        reply["target"] = "a" * 40
    elif problem == "missing-evidence":
        reply["inspected_evidence_refs"] = ["exact-diff"]
    elif problem == "old-reply":
        reply["observed_at"] = START
    elif problem == "wrong-sender":
        reply["source_thread_id"] = "not-the-acknowledged-child"
    elif problem == "before-main":
        state["main"]["started_at"] = "2026-11-30T10:06:00Z"
    elif problem == "orphan":
        review["stage"] = "other-stage"
    elif problem == "same-ref":
        reply["evidence_ref"] = review["ack"]["evidence_ref"]
    elif problem == "mutable-state-target":
        state["review_target"] = review["target"] = reply["target"] = "a" * 40
    elif problem == "substring-evidence":
        reply["inspected_evidence_refs"] = "some-exact-diff-and-test-receipt"
    else:
        author = {**review, "role": "implementer", "dispatch_id": "d2",
                  "ack": {**review["ack"], "dispatch_id": "d2"}}
        state["dispatches"].insert(0, author)
    assert status(invoke)["review"]["candidate_for_commit"] is False


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "case, expected",
    [("changed", "RECEIVED"), ("pending", "PENDING"), ("tie", "UNVERIFIED")],
)
def test_latest_acknowledged_reviewer_controls_decision(run, case, expected, reverse):
    invoke, _, state, first, _ = run
    next_review = deepcopy(first)
    next_review.update(thread_id="another-child", dispatch_id="dispatch-2")
    next_review["ack"].update(
        thread_id="another-child", dispatch_id="dispatch-2",
        evidence_ref="another-ack", observed_at=ACK if case == "tie" else "2026-11-30T10:06:00Z",
    )
    next_review["result"].update(
        source_thread_id="another-child", dispatch_id="dispatch-2", evidence_ref="another-result",
        observed_at="2026-11-30T10:09:00Z", verdict="CHANGES_REQUESTED",
    )
    if case == "pending":
        next_review.pop("result")
    state["dispatches"] = [next_review, first] if reverse else [first, next_review]
    result = status(invoke)["review"]
    assert result["status"] == expected
    assert result["candidate_for_commit"] is False
    if case == "changed":
        assert result["decision"] == "CHANGES_REQUESTED"
    if case == "tie":
        assert "ambiguous" in result["reason"]


def test_route_holds_or_escalates_once_at_the_exact_budget_limit(run):
    invoke, route, _, _, _ = run
    route["attempts"] = [failed(1)]
    assert status(invoke)["routes"][0]["status"] == "RETRY"
    route["attempts"].append(failed(2, failure_class="environment"))
    assert status(invoke)["routes"][0]["status"] == "HOLD"
    route["attempts"][1] = failed(2)
    assert status(invoke)["routes"][0]["status"] == "ESCALATE"
    route["budget_remaining"] = 7
    assert status(invoke)["routes"][0]["status"] == "HOLD"
    route["budget_remaining"] = 8
    route["attempts"].append(failed(3, profile="fallback"))
    assert status(invoke)["routes"][0]["status"] == "HOLD"


def test_model_with_no_effort_control_is_valid_unless_stage_requires_effort(run):
    invoke, route, _, _, _ = run
    route["candidates"] = [profile("fixed-effort", 3, effort=None)]
    assert status(invoke)["routes"][0]["profile"]["id"] == "fixed-effort"
    route["required_effort"] = "high"
    assert status(invoke)["routes"][0]["status"] == "HOLD"


def test_repeat_failure_cannot_reuse_one_evidence_reference(run):
    invoke, route, _, _, _ = run
    route["attempts"] = [failed(1), failed(2, evidence_ref=" validation-1 ")]
    assert status(invoke)["routes"][0]["status"] == "HOLD"


def test_approval_freezes_bytes_and_verifies_model_only(run):
    invoke, _, _, review, native = run
    review["result"]["effective_model"] = "agent-self-report"
    pending = status(invoke, events=[{**native, "trusted": True}])
    assert pending["dispatches"][0]["effective_model"] == "UNKNOWN"
    approved = status(invoke, events=[native], approve=True)
    observed = approved["dispatches"][0]
    assert observed["effective_model"] == "server-reported"
    assert observed["effective_effort"] == "UNKNOWN"
    assert invoke(events=[native], approve=True, changed_digest=True).returncode == 2


@pytest.mark.parametrize("field,value", [
    ("task_id", "other-task"), ("invocation_id", "wrong-dispatch"),
    ("parent_id", "another-parent"), ("role", "implementer"), ("observed_at", NOW),
    ("synthetic", True),
])
def test_approved_capture_still_needs_exact_binding(run, field, value):
    invoke, _, _, _, native = run
    observed = status(invoke, events=[{**native, field: value}], approve=True)["dispatches"][0]
    assert observed["effective_model"] == "UNKNOWN"


def test_conflicting_reroutes_are_unknown(run):
    invoke, _, _, _, native = run
    conflict = {**native, "event": {**native["event"], "params": {
        **native["event"]["params"], "toModel": "other-server-model",
    }}}
    assert status(invoke, events=[native, conflict], approve=True)["dispatches"][0]["effective_model"] == "UNKNOWN"


@pytest.mark.parametrize("key,bad", [("fromModel", "different-request"), ("turnId", "wrong-turn"),
                                    ("threadId", "other-child")])
def test_reroute_needs_matching_request_and_native_turn(run, key, bad):
    invoke, _, _, _, native = run
    native["event"]["params"][key] = bad
    assert status(invoke, events=[native], approve=True)["dispatches"][0]["effective_model"] == "UNKNOWN"


@pytest.mark.parametrize("placeholder", ["UNKNOWN", "Auto", "<synthetic>", "inherit"])
def test_codex_reroute_does_not_verify_model_placeholders(run, placeholder):
    invoke, _, _, _, native = run
    native["event"]["params"]["toModel"] = placeholder
    observed = status(invoke, events=[native], approve=True)["dispatches"][0]
    assert observed["effective_model"] == "UNKNOWN"
    assert observed["native_candidates"] == []


def test_main_capture_is_bound_independently_from_subagent_results(run):
    invoke, _, state, _, native = run
    state["main"].update(platform="codex_app_server", turn_id="main-turn", requested_model="main-request")
    main_event = {
        **native, "invocation_id": "main-1", "parent_id": None, "role": "main",
        "event": {"method": "model/rerouted", "params": {
            "threadId": "main", "turnId": "main-turn", "fromModel": "main-request", "toModel": "main-destination",
        }},
    }
    approved = status(invoke, events=[main_event], approve=True)
    assert approved["main"]["effective_model"] == "main-destination"
    assert approved["main"]["requested_model"] == "main-request"
    assert approved["dispatches"][0]["effective_model"] == "UNKNOWN"


def test_approved_copilot_subagent_requires_native_agent_and_reports_present_effort(run):
    invoke, _, _, review, native = run
    review.update(platform="copilot_cli", native_session_id="copilot-session",
                  native_event_id="usage-1", native_agent_id="native-reviewer",
                  native_parent_tool_use_id="parent-call")
    frame = {
        "jsonrpc": "2.0", "method": "session.event",
        "params": {"sessionId": "copilot-session", "event": {
            "id": "usage-1", "timestamp": ACK, "type": "assistant.usage", "agentId": "native-reviewer",
            "data": {"model": "actual-model", "reasoningEffort": "high"},
        }},
    }
    capture = {**native, "platform": "copilot_cli", "event": frame}
    observed = status(invoke, events=[capture], approve=True)["dispatches"][0]
    assert observed["effective_model"] == "actual-model"
    assert observed["effective_effort"] == "high"
    frame["params"]["event"]["agentId"] = "unrelated-agent"
    rejected = status(invoke, events=[capture], approve=True)["dispatches"][0]
    assert rejected["effective_model"] == "UNKNOWN"
    assert rejected["effective_effort"] == "UNKNOWN"
