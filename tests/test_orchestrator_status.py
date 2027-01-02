from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from threading import Event

import pytest

from governance_tools import orchestrator_status
from governance_tools.orchestrator_status import advance, main, reconcile_report, repair_trigger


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

    def invoke(events=None, approve=False, changed_digest=False, extra_routes=()):
        packet_path = tmp_path / "task.md"
        packet = {
            "run_state": "run-state.md", "routes": [route, *extra_routes],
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


def test_persisted_accept_with_explicit_hold_is_not_a_commit_candidate(run):
    invoke, _, _, review, _ = run
    review["result"]["reason"] = "Human security decision required."
    result = status(invoke)["review"]
    assert result["status"] == "HOLD"
    assert result["candidate_for_commit"] is False
    assert "decision" not in result


@pytest.mark.parametrize(("reason", "candidate"), [
    ("temporary worker timeout", True),
    ("Worker requires human-readable logs after temporary worker timeout.", True),
    ("Worker on hold after security scan timed out.", True),
    ("Human security decision required.", False),
    ("Mission grant revoked.", False),
])
def test_independent_review_respects_only_authority_holds_from_other_routes(run, reason, candidate):
    invoke, route, state, _, _ = run
    worker = {**route, "stage": "independent", "role": "worker"}
    state["advance"] = {"attempts": [{"stage": worker["stage"], "role": worker["role"],
                                     "attempt_id": "worker-1", "status": "HOLD", "reason": reason}]}

    assert status(invoke, extra_routes=[worker])["review"]["candidate_for_commit"] is candidate


def test_completed_review_without_attempt_evidence_is_not_a_commit_candidate(run):
    invoke, _, state, review, _ = run
    state["advance"] = {"attempts": [{"stage": review["stage"], "role": review["role"],
                                     "attempt_id": review["dispatch_id"], "status": "COMPLETED",
                                     "review_decision": "ACCEPT_FOR_COMMIT", "evidence_ref": "fixture:review"}]}
    assert status(invoke)["review"]["candidate_for_commit"] is True

    del state["advance"]["attempts"][0]["evidence_ref"]
    assert status(invoke)["review"]["candidate_for_commit"] is False


@pytest.mark.parametrize("alias", ["file symlink", "directory redirect"])
def test_relative_unit_rejects_run_state_redirect_outside_controller_memory(tmp_path, monkeypatch, capsys, alias):
    from governance_tools.orchestrator_status import main

    memory = tmp_path / "memory"
    memory.mkdir()
    packet = memory / "task.md"
    state_name = "run-state.md"
    state_ref = state_name if alias == "file symlink" else f"redirect/{state_name}"
    routing = {"run_state": state_ref, "routes": []}
    packet.write_text(f"## identity\n\n- task_id: task\n\n## routing\n\n```json\n{json.dumps(routing)}\n```\n",
                      encoding="utf-8")
    outside = tmp_path / state_name
    state = {"task_id": "task", "as_of": NOW, "dispatches": [],
             "main": {"thread_id": "main", "invocation_id": "main-1", "started_at": START}}
    outside.write_text(f"## routing observations\n\n```json\n{json.dumps(state)}\n```\n", encoding="utf-8")
    redirect = memory / "redirect"
    if alias == "file symlink":
        try:
            (memory / state_name).symlink_to(outside)
        except OSError as error:
            pytest.skip(f"cannot create a file symlink: {error}")
    elif sys.platform == "win32":
        # A junction exercises the reparse-point guard without symlink privileges.
        # Point to a sibling so test cleanup never walks a directory cycle.
        target = tmp_path / "external"
        target.mkdir()
        outside.rename(target / state_name)
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(redirect), str(target)],
                       check=True, capture_output=True)
    else:
        target = tmp_path / "external"
        target.mkdir()
        outside.rename(target / state_name)
        redirect.symlink_to(target, target_is_directory=True)
    monkeypatch.chdir(tmp_path)
    assert main(["--unit", "task=memory/task.md"]) == 2
    [[task, status_name, reason]] = json.loads(capsys.readouterr().out)
    assert (task, status_name) == ("task", "UNKNOWN")
    assert "redirected or uncontained controller file" in reason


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


def advance_route(stage, *parents, writes=(), role="worker"):
    return {
        "stage": stage, "role": role, "tier": "T2", "provider": "openai", "budget_remaining": 8,
        "write_paths": list(writes), "depends_on": [{"stage": parent, "role": "worker"} for parent in parents],
        "candidates": [profile("primary", 4)],
    }


@pytest.fixture
def advance_flow(tmp_path):
    packet_path = tmp_path / "task.md"
    state_path = tmp_path / "run-state.md"
    fence = "```"

    def create(routes, state=None):
        routing = {"run_state": state_path.name, "routes": routes,
                   "review": {"target": TARGET, "evidence_refs": ["exact-diff", "test-receipt"]}}
        packet = f"## identity\n\n- task_id: task\n\n## routing\n\n{fence}json\n{json.dumps(routing)}\n{fence}\n"
        packet_path.write_bytes(packet.replace("\n", "\r\n").encode())
        if state is None:
            state = {"task_id": "task", "as_of": NOW, "main": {
                "thread_id": "main", "invocation_id": "main-turn", "started_at": START,
            }, "dispatches": []}
        text = f"前言\n\n## routing observations\n\n{fence}json\n{json.dumps(state)}\n{fence}\n\n## appendix\n\n保留\n"
        state_path.write_bytes(text.replace("\n", "\r\n").encode())
        return hashlib.sha256(packet_path.read_bytes()).hexdigest()

    def execute(dispatch, digest, authorize=lambda *_: True, *, authority_binding=None):
        return advance(packet_path, approved_packet_sha256=digest, authorize=authorize, dispatch=dispatch,
                       authority_binding=authority_binding)

    return create, execute, state_path


def advance_statuses(result):
    return {item["stage"]: item["status"] for item in result["advance"]["routes"]}


def test_inventory_holds_merge_only_dependency_with_open_pr(advance_flow, monkeypatch):
    from governance_tools import t0_delivery_status

    create, _, state_path = advance_flow
    create([advance_route("implement")])
    packet = state_path.with_name("task.md")
    assert list(orchestrator_status.inspect_inventory({"task": packet}))[0][1] == "READY"
    document = packet.read_text(encoding="utf-8").replace(
        "- task_id: task", "- task_id: task\n- depends_on_merged: owner/repo#123", 1)
    packet.write_text(document, encoding="utf-8")

    def open_pull_request(command, *, timeout):
        assert command == ["gh", "api", "repos/owner/repo/pulls/123"]
        return json.dumps({"number": 123, "merged": False, "state": "open",
                           "base": {"repo": {"full_name": "owner/repo"}}})

    monkeypatch.setattr(t0_delivery_status, "_runner", open_pull_request)
    assert list(orchestrator_status.inspect_inventory({"task": packet})) == [
        ("task", "HOLD", "dependency has not merged"),
    ]


def test_advance_runs_newly_eligible_route_while_an_independent_worker_is_active(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first"), advance_route("independent"), advance_route("next", "first")])
    independent_started = Event()
    next_started = Event()
    calls = []

    def dispatcher(task_id, route, selected, attempt_id):
        stage = route["stage"]
        calls.append((stage, attempt_id))
        assert task_id == "task" and selected["id"] == "primary"
        if stage == "independent":
            independent_started.set()
            assert next_started.wait(4), "a ready dependent was delayed until the unrelated worker finished"
        elif stage == "first":
            assert independent_started.wait(4)
        else:
            next_started.set()
        return {"status": "COMPLETED", "evidence_ref": f"fixture:{stage}"}

    result = execute(dispatcher, approved)
    assert set(advance_statuses(result).values()) == {"COMPLETED"}
    assert len({attempt for _, attempt in calls}) == 3
    assert result["dispatches"] == []  # Deterministic adapter evidence cannot fabricate a native observation.
    assert result["commit_authorized"] is result["push_authorized"] is False
    before = state_path.read_bytes()
    assert before.startswith("前言\r\n".encode()) and before.endswith("保留\r\n".encode())
    assert execute(dispatcher, approved) == result
    assert len(calls) == 3 and before == state_path.read_bytes()


def test_advance_holds_unqualified_or_unauthorized_work_and_releases_independent_branches(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([
        advance_route("bad"), advance_route("incomplete"), advance_route("denied"),
        advance_route("blocked", "bad"), advance_route("later", "blocked"), advance_route("standalone"),
    ])

    def dispatcher(_, route, *_unused):
        match route["stage"]:
            case "bad":
                return {"status": "FAILED", "evidence_ref": "fixture:failed"}
            case "incomplete":
                return {"status": "COMPLETED"}
            case "standalone":
                return {"status": "COMPLETED", "evidence_ref": "fixture:standalone"}
        pytest.fail("blocked or denied route reached the adapter")

    result = execute(dispatcher, approved, lambda _, route, _profile: route["stage"] != "denied")
    assert advance_statuses(result) == {
        "bad": "FAILED", "incomplete": "HOLD", "denied": "HOLD", "blocked": "BLOCKED",
        "later": "BLOCKED", "standalone": "COMPLETED",
    }
    assert {item["stage"] for item in result["advance"]["attempts"]} == {"bad", "incomplete", "standalone"}
    assert b"fixture:failed" in state_path.read_bytes()


def test_advance_reserves_before_dispatch_and_concurrent_caller_does_not_replay(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first"), advance_route("second"), advance_route("third")])
    entered, release = Event(), Event()
    calls = []

    def dispatcher(_task_id, _route, _profile, attempt_id):
        calls.append(attempt_id)
        if len(calls) == 2:
            entered.set()
        assert release.wait(4)
        return {"status": "COMPLETED", "evidence_ref": "fixture:done"}

    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(execute, dispatcher, approved)
        try:
            assert entered.wait(4)
            assert state_path.read_bytes().count(b'"status": "RESERVED"') == 2
            result = execute(dispatcher, approved)
            assert advance_statuses(result) == {"first": "HOLD", "second": "HOLD", "third": "HOLD"}
            assert result["advance"]["routes"][2]["reason"] == "Run State capacity is occupied by reserved attempts"
        finally:
            release.set()
        assert set(advance_statuses(worker.result(timeout=4)).values()) == {"COMPLETED"}
    assert len(set(calls)) == len(calls) == 3


def test_advance_interrupted_attempt_stays_reserved_and_is_not_automatically_replayed(advance_flow):
    create, execute, _ = advance_flow
    approved = create([advance_route("first"), advance_route("after", "first")])

    def interrupted(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(interrupted, approved)
    result = execute(lambda *_: pytest.fail("an interrupted attempt was replayed"), approved)
    assert advance_statuses(result) == {"first": "HOLD", "after": "BLOCKED"}
    assert result["advance"]["attempts"][0]["status"] == "RESERVED"


@pytest.mark.parametrize("routes, problem", [
    ([advance_route("first", "missing")], "undeclared dependency"),
    ([advance_route("first", "second"), advance_route("second", "first")], "cycle"),
    ([advance_route("first", writes=["src/owned"]), advance_route("second", writes=["SRC/owned/file"])], "overlapping"),
    ([advance_route("first", writes=["src/../outside"])], "unsafe relative path"),
    ([advance_route("first", writes=["src/NUL.txt"])], "unsafe relative path"),
])
def test_advance_rejects_invalid_graph_before_side_effects(advance_flow, routes, problem):
    create, execute, state_path = advance_flow
    approved = create(routes)
    before = state_path.read_bytes()
    with pytest.raises(ValueError, match=problem):
        execute(lambda *_: pytest.fail("invalid graph reached adapter"), approved)
    assert state_path.read_bytes() == before


def test_advance_freezes_packet_and_run_state_binding(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    reject_dispatch = lambda *_: pytest.fail("invalid approval reached adapter")
    with pytest.raises(ValueError, match="approved bytes"):
        execute(reject_dispatch, "ab" * 32)
    execute(lambda *_: {"status": "COMPLETED", "evidence_ref": "fixture:done"}, approved)
    state_path.write_bytes(state_path.read_bytes().replace(b'"invocation_id": "main-turn"',
                                                          b'"invocation_id": "other"', 1))
    with pytest.raises(ValueError, match="different approved packet or invocation"):
        execute(reject_dispatch, approved)


@pytest.mark.parametrize("change", [None, {"expected_head": "c" * 40}, {"approved_profiles": []},
                                    {"worktree": "other-worktree"}])
def test_advance_cannot_reuse_terminal_state_under_changed_authority(advance_flow, change, monkeypatch):
    # The fixture worktrees are labels, not repositories. Repository admission
    # is covered in test_auto01b_admission_scope; this test isolates reuse.
    monkeypatch.setattr(orchestrator_status, "_governed_worktree", lambda _worktree: False)
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    authority = {"expected_head": TARGET, "worktree": "fixture-worktree", "approved_profiles": ["primary"]}
    original = execute(lambda *_: {"status": "COMPLETED", "evidence_ref": "fixture:done"}, approved,
                       authority_binding=authority)
    reject_dispatch = lambda *_: pytest.fail("changed dispatch authority reached adapter")
    before = state_path.read_bytes()
    with pytest.raises(ValueError, match="different dispatch authority"):
        execute(reject_dispatch, approved, authority_binding=None if change is None else {**authority, **change})
    assert state_path.read_bytes() == before
    assert execute(reject_dispatch, approved, authority_binding=authority) == original


def test_advance_rejects_noncanonical_attempt_identity(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    result = execute(lambda *_: {"status": "HOLD"}, approved)
    attempt = result["advance"]["attempts"][0]
    assert "reason" in attempt
    state_path.write_bytes(state_path.read_bytes().replace(attempt["attempt_id"].encode(), b"../other"))
    with pytest.raises(ValueError, match="invalid|malformed"):
        execute(lambda *_: pytest.fail("forged attempt identifier reached adapter"), approved)


@pytest.mark.parametrize("issue", [None, "wrong-parent", "wrong-target", "missing", "held", "controller-security"])
def test_advance_review_requires_accepted_native_observation(advance_flow, issue):
    create, execute, state_path = advance_flow
    approved = create([advance_route("review", role="reviewer")])
    if issue == "controller-security":
        from governance_tools.orchestrator_status import _json_block, _save_advance_state, _section_match

        source = state_path.read_bytes()
        section = _section_match(source.decode(), "routing observations")
        state = _json_block(section[1])
        state["block_class"] = "security"
        _save_advance_state(state_path, source, section, state)

    def dispatcher(_task, _route, _profile, attempt_id):
        stamp = datetime.now(timezone.utc).isoformat()
        binding = {"dispatch_id": attempt_id, "parent_id": "main"}
        target = "e" * 40 if issue == "wrong-target" else TARGET
        observation = {**binding, "stage": "review", "role": "reviewer", "thread_id": "review-child",
                       "started_at": stamp, "fresh_context": True, "target": target,
                       "ack": {**binding, "thread_id": "review-child", "observed_at": stamp,
                               "evidence_ref": "fixture:native-ack"},
                       "result": {**binding, "source_thread_id": "review-child", "target": target,
                                  "observed_at": stamp, "evidence_ref": "fixture:native-result",
                                  "verdict": "pass", "inspected_evidence_refs": ["exact-diff", "test-receipt"]}}
        if issue == "wrong-parent":
            observation["ack"]["parent_id"] = "someone-else"
        return {"status": "HOLD" if issue == "held" else "COMPLETED", "evidence_ref": "fixture:verified-review",
                "observation": None if issue == "missing" else observation}

    result = execute(dispatcher, approved)
    assert advance_statuses(result)["review"] == ("COMPLETED" if issue is None else "HOLD")
    assert result["review"]["candidate_for_commit"] is (issue is None)
    assert result["commit_authorized"] is False


@pytest.mark.parametrize("decision", ["ACCEPT_FOR_COMMIT", None])
def test_completed_review_without_dispatch_holds_review_and_dependent(advance_flow, decision):
    create, execute, state_path = advance_flow
    after = advance_route("after")
    after["depends_on"] = [{"stage": "review", "role": "reviewer"}]
    digest = create([advance_route("review", role="reviewer"), after])
    from governance_tools.orchestrator_status import _json_block, _save_advance_state, _section_match

    source = state_path.read_bytes()
    section = _section_match(source.decode(), "routing observations")
    state = _json_block(section[1])
    state["advance"] = {
        "packet_sha256": digest,
        "main": state["main"],
        "authority": None,
        "attempts": [{"stage": "review", "role": "reviewer", "attempt_id": "a" * 32,
                      "status": "COMPLETED", "evidence_ref": "fixture:review"}],
    }
    if decision is not None:
        state["advance"]["attempts"][0]["review_decision"] = decision
    _save_advance_state(state_path, source, section, state)
    saved = state_path.read_bytes()
    dispatched = []
    result = execute(lambda *args: dispatched.append(args), digest)
    assert advance_statuses(result) == {"review": "HOLD", "after": "HOLD"}
    assert not result["review"]["candidate_for_commit"]
    assert dispatched == []
    assert state_path.read_bytes() == saved


def test_advance_uses_trusted_run_state_reader_before_saving(advance_flow, monkeypatch):
    from governance_tools import review_evidence

    create, execute, state_path = advance_flow
    digest = create([advance_route("work")])
    source = state_path.read_bytes()
    safe_read = review_evidence.read_controller_file
    roots = []

    def reject_second_read(path, root):
        assert path == state_path
        roots.append(root)
        if len(roots) == 2:
            raise ValueError("Run State no longer safe to open")
        return safe_read(path, root)

    monkeypatch.setattr(review_evidence, "read_controller_file", reject_second_read)
    dispatched = []
    with pytest.raises(ValueError, match="Run State no longer safe to open"):
        execute(lambda *args: dispatched.append(args), digest)
    assert roots == [state_path.parent, state_path.parent]
    assert dispatched == []
    assert state_path.read_bytes() == source


def _carrier_result(route, attempt_id, thread, *, target=None, refs=(), verdict=None):
    t = datetime.now(timezone.utc).isoformat()
    binding = {"dispatch_id": attempt_id, "parent_id": "main"}
    ref = f"fixture:{route['stage']}"
    observation = {
        **binding, "stage": route["stage"], "role": route["role"], "thread_id": thread,
        "started_at": t, "fresh_context": True, "target": target,
        "ack": {**binding, "thread_id": thread, "observed_at": t, "evidence_ref": ref + "#ack"},
        "result": {**binding, "source_thread_id": thread, "observed_at": t, "evidence_ref": ref + "#result",
                   "target": target, "verdict": verdict, "inspected_evidence_refs": list(refs)},
    }
    return {"status": "COMPLETED", "evidence_ref": ref, "observation": observation}


def test_advance_validates_both_completed_reviews_by_attempt_id(advance_flow):
    create, execute, _ = advance_flow
    first = advance_route("first-review", role="reviewer")
    second = advance_route("second-review", role="reviewer")
    second["depends_on"] = [{"stage": first["stage"], "role": first["role"]}]
    digest = create([first, second])

    def dispatch(_, route, _profile, attempt_id):
        return _carrier_result(route, attempt_id, route["stage"] + "-child", target=TARGET,
                               refs=("exact-diff", "test-receipt"), verdict="pass")

    result = execute(dispatch, digest)
    assert advance_statuses(result) == {"first-review": "COMPLETED", "second-review": "COMPLETED"}


def test_independent_reviews_can_settle_in_reverse_acknowledgement_order(advance_flow):
    create, execute, state_path = advance_flow
    early = advance_route("early", role="reviewer")
    late = advance_route("late", role="reviewer")
    digest = create([early, late])
    packet_path = state_path.with_name("task.md")
    task, packet = orchestrator_status._packet(packet_path.read_text(encoding="utf-8"))
    source, section, state, _, _ = orchestrator_status._advance_state(
        state_path, task, packet, digest, orchestrator_status._dependencies(packet["routes"]),
        None, packet_path=packet_path,
    )
    pending = []
    for route, identifier, acknowledged in [(early, "a" * 32, ACK), (late, "b" * 32, END)]:
        attempt = {"stage": route["stage"], "role": "reviewer", "attempt_id": identifier,
                   "status": "RESERVED", "reserved_at": START}
        state["advance"]["attempts"].append(attempt)
        result = _carrier_result(route, identifier, route["stage"] + "-child", target=TARGET,
                                 refs=("exact-diff", "test-receipt"), verdict="pass")
        observation = result["observation"]
        observation["started_at"] = START
        observation["ack"]["observed_at"] = acknowledged
        observation["result"]["observed_at"] = NOW
        pending.append((attempt, result))

    for attempt, result in reversed(pending):
        orchestrator_status._finish_attempt(state, attempt, result, packet, packet_path=packet_path)
        assert attempt["status"] == "COMPLETED"
    orchestrator_status._save_advance_state(state_path, source, section, state, packet_path)

    result = execute(lambda *_: pytest.fail("completed review was dispatched again"), digest)
    assert [row["stage"] for row in result["dispatches"]] == ["late", "early"]
    assert advance_statuses(result) == {"early": "COMPLETED", "late": "COMPLETED"}


@pytest.mark.parametrize(("stage", "expected"), [("review", "HOLD"), ("independent", None)])
def test_advance_missing_completed_evidence_is_local_to_reviewer(advance_flow, stage, expected):
    create, execute, state_path = advance_flow
    after = advance_route("after")
    after["depends_on"] = [{"stage": "review", "role": "reviewer"}]
    digest = create([advance_route("review", role="reviewer"), after, advance_route("independent")])

    def dispatch(_, route, _profile, attempt_id):
        return _carrier_result(route, attempt_id, route["stage"] + "-child", target=TARGET,
                               refs=("exact-diff", "test-receipt"), verdict="pass")

    assert set(advance_statuses(execute(dispatch, digest)).values()) == {"COMPLETED"}
    source = state_path.read_bytes()
    section = orchestrator_status._section_match(source.decode(), "routing observations")
    state = orchestrator_status._json_block(section[1])
    attempt = next(row for row in state["advance"]["attempts"] if row["stage"] == stage)
    del attempt["evidence_ref"]
    orchestrator_status._save_advance_state(state_path, source, section, state)

    def no_dispatch(*_):
        pytest.fail("completed route was dispatched again")

    if expected is None:
        with pytest.raises(ValueError, match="malformed"):
            execute(no_dispatch, digest)
    else:
        assert advance_statuses(execute(no_dispatch, digest)) == {
            "review": expected, "after": expected, "independent": "COMPLETED",
        }


def test_advance_rejects_two_concurrent_authors_reusing_one_carrier_thread(advance_flow):
    create, execute, _ = advance_flow
    approved = create([advance_route("first"), advance_route("second")])

    def dispatch(_, route, _profile, attempt_id):
        return _carrier_result(route, attempt_id, "same-thread")

    result = execute(dispatch, approved)
    assert sorted(advance_statuses(result).values()) == ["COMPLETED", "HOLD"]
    assert len(result["dispatches"]) == 1
    assert result["dispatches"][0]["thread_id"] == "same-thread"
    assert execute(lambda *_: pytest.fail("reserved native author was replayed"), approved) == result


def _test_repair_routes():
    def ref(stage, role):
        return {"stage": stage, "role": role}

    def route(stage, role, operation, *parents, **extras):
        return {**advance_route(stage, role=role), "operation": operation,
                "depends_on": [ref(*parent) for parent in parents], **extras}

    guard = {"repair_for": ref("review", "reviewer"), "repair_on_test_failure": True}
    return [
        route("implement", "implementer", "implement_patch"),
        route("test", "tester", "test_candidate", ("implement", "implementer"), tier="T0"),
        route("review", "reviewer", "review_candidate", ("test", "tester"), freeze_from=ref("test", "tester")),
        route("correct", "implementer", "implement_patch", ("review", "reviewer"), **guard),
        route("retest", "tester", "test_candidate", ("correct", "implementer"), tier="T0", **guard),
        route("rereview", "reviewer", "review_candidate", ("retest", "tester"),
              freeze_from=ref("retest", "tester"), **guard),
    ]


@pytest.mark.parametrize(("initial", "retry", "expected_review", "expected_correction"), [
    ("assertion", "pass", "BLOCKED", ["correct", "retest", "rereview"]),
    ("assertion", "assertion", "BLOCKED", ["correct", "retest"]),
    ("unauthorized-correction", "pass", "BLOCKED", []),
    ("host-hold", "pass", "BLOCKED", []),
    ("unknown-failure", "pass", "BLOCKED", []),
    ("invalid-digest", "pass", "BLOCKED", []),
    ("legacy", "pass", "BLOCKED", []),
    ("request-changes", "pass", "COMPLETED", ["correct", "retest", "rereview"]),
    ("accept", "pass", "COMPLETED", []),
])
def test_advance_routes_only_evidenced_failures_through_one_correction(
        advance_flow, initial, retry, expected_review, expected_correction):
    create, execute, _ = advance_flow
    routes = _test_repair_routes()
    if initial == "legacy":
        for route in routes:
            route.pop("repair_on_test_failure", None)
    approved = create(routes)
    calls = []
    digest = "b" * 64

    def dispatch(_, route, _profile, attempt_id):
        stage = route["stage"]
        calls.append(stage)
        ref = f"fixture:{stage}"
        if stage == "test" and initial == "host-hold":
            return {"status": "HOLD", "reason": "pytest did not start"}
        if (stage == "test" and initial not in {"request-changes", "accept"}) or (
                stage == "retest" and retry == "assertion"):
            result = {"status": "FAILED", "evidence_ref": ref}
            if initial != "unknown-failure":
                result.update(failure_kind="product_test_failure", receipt_sha256=(
                    "invalid" if initial == "invalid-digest" else digest))
            return result
        if stage in {"test", "retest"}:
            return {"status": "COMPLETED", "evidence_ref": ref,
                    "review_candidate": {"target": digest, "evidence_refs": [ref]}}
        if stage in {"review", "rereview"}:
            verdict = "changes requested" if stage == "review" and initial == "request-changes" else "pass"
            source = route["freeze_from"]["stage"]
            return _carrier_result(route, attempt_id, stage + "-child", target=digest,
                                   refs=(f"fixture:{source}",), verdict=verdict)
        return {"status": "COMPLETED", "evidence_ref": ref}

    result = execute(dispatch, approved, lambda _, route, _profile: (
        route["stage"] != "correct" or initial != "unauthorized-correction"))
    statuses = advance_statuses(result)
    assert statuses["review"] == expected_review
    assert [stage for stage in calls if stage in {"correct", "retest", "rereview"}] == expected_correction
    assert result["review"]["candidate_for_commit"] is ("rereview" in expected_correction or initial == "accept")
    attempts = {(item["stage"], item["role"]): item for item in result["advance"]["attempts"]}
    trigger = repair_trigger({"routes": routes}, routes[3], attempts)
    if initial in {"assertion", "unauthorized-correction"}:
        assert trigger == ("product_test_failure", ("test", "tester"))
        assert attempts[("test", "tester")]["receipt_sha256"] == digest
    elif initial == "request-changes":
        assert trigger == ("review_changes_requested", ("review", "reviewer"))
    else:
        assert trigger is None
    if initial == "invalid-digest":
        assert statuses["test"] == "HOLD"
        assert "failure_kind" not in attempts[("test", "tester")]
    if retry == "assertion":
        assert statuses["retest"] == "FAILED" and statuses["rereview"] == "BLOCKED"


@pytest.mark.parametrize(("index", "changes", "error"), [
    (0, {"repair_on_test_failure": False}, "boolean on a guarded repair route"),
    (3, {"repair_on_test_failure": "true"}, "boolean on a guarded repair route"),
    (3, {"repair_on_test_failure": False}, "opt-in across one correction lane"),
    (2, {"freeze_from": None}, "original direct T0 test dependency"),
    (1, {"tier": "T2"}, "original direct T0 test dependency"),
    (3, {"depends_on": [{"stage": "review", "role": "reviewer"}, {"stage": "test", "role": "tester"}]},
     "single reviewer, correction, retest, rereview chain"),
])
def test_advance_rejects_unbound_test_repair_before_dispatch(advance_flow, index, changes, error):
    create, execute, state_path = advance_flow
    routes = _test_repair_routes()
    routes[index].update(changes)
    approved = create(routes)
    before = state_path.read_bytes()
    with pytest.raises(ValueError, match=error):
        execute(lambda *_: pytest.fail("unbound repair reached the adapter"), approved)
    assert state_path.read_bytes() == before


def test_advance_rejects_malformed_saved_test_failure_before_dispatch(advance_flow):
    create, execute, state_path = advance_flow
    approved = create(_test_repair_routes())
    receipt_digest = "a" * 64

    def dispatch(_, route, *_unused):
        if route["stage"] == "implement":
            return {"status": "COMPLETED", "evidence_ref": "fixture:patch"}
        assert route["stage"] == "test"
        return {"status": "FAILED", "failure_kind": "product_test_failure",
                "evidence_ref": "fixture:test", "receipt_sha256": receipt_digest}

    execute(dispatch, approved, lambda _, route, _profile: route["stage"] != "correct")
    state_path.write_bytes(state_path.read_bytes().replace(receipt_digest.encode(), b"malformed"))
    with pytest.raises(ValueError, match="unqualified product test failure"):
        execute(lambda *_: pytest.fail("malformed receipt reached the adapter"), approved)


def interrupted_reservation(advance_flow, routes, receipt=None):
    create, execute, state_path = advance_flow
    digest = create(routes)

    def interrupted(_task, _route, _profile, attempt_id):
        if receipt is not None:
            (state_path.parent / f"dispatch-{attempt_id}.json").write_bytes(receipt(attempt_id))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(interrupted, digest)
    return state_path.parent / "task.md"


def test_reconcile_interrupted_read_only_and_packet_change(advance_flow):
    packet = interrupted_reservation(advance_flow, [advance_route("first"), advance_route("after", "first")])
    for sidecar in packet.parent.glob("*.advance.lock"):
        sidecar.unlink()
    snapshot = lambda: {p.relative_to(packet.parent): p.read_bytes() for p in packet.parent.rglob("*") if p.is_file()}
    before = snapshot()
    report = reconcile_report(packet)
    assert snapshot() == before
    assert report["packet_matches_ledger"] is True
    assert report["reserved_count"] == 1 and report["capacity_blocked"] is False
    item = report["reserved"][0]
    assert item["receipt"] == {"path": f"dispatch-{item['attempt_id']}.json", "state": "absent"}
    assert item["dependents_blocked"] == ["after"]
    assert item["next_step"] == "relaunch_with_new_run_state"
    packet.write_bytes(packet.read_bytes() + b"\n")
    assert reconcile_report(packet)["packet_matches_ledger"] is False


def test_reconcile_receipt_states(advance_flow):
    packet = interrupted_reservation(advance_flow, [advance_route("first")],
        lambda aid: json.dumps({"attempt_id": aid, "status": "COMPLETED"}).encode())
    item = reconcile_report(packet)["reserved"][0]
    receipt = packet.parent / item["receipt"]["path"]
    assert item["receipt"] == {"path": receipt.name, "state": "present",
                               "sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(), "status": "COMPLETED"}
    for content in (b"{", b'{"attempt_id":"different"}'):
        receipt.write_bytes(content)
        assert reconcile_report(packet)["reserved"][0]["receipt"]["state"] == "unreadable"


def test_reconcile_capacity_and_test_candidate(advance_flow):
    packet = interrupted_reservation(advance_flow, [advance_route("first"), advance_route("second"), advance_route("third")])
    report = reconcile_report(packet)
    assert report["reserved_count"] == 2 and report["capacity_blocked"] is True
    data = packet.read_bytes().replace(b'"stage": "first"', b'"operation": "test_candidate", "stage": "first"', 1)
    packet.write_bytes(data)
    item = reconcile_report(packet)["reserved"][0]
    assert item["next_step"] == "inspect_worktree"
    assert item["requires"] == ["confirm_no_live_advance", "owner_approved_new_task_packet", "worktree_without_candidate_changes"]


def test_reconcile_empty_and_cli(advance_flow, capsys):
    create, _, state_path = advance_flow
    create([advance_route("first")])
    packet = state_path.parent / "task.md"
    report = reconcile_report(packet)
    assert report["reserved"] == [] and report["reserved_count"] == 0
    assert report["packet_matches_ledger"] is None and report["capacity_blocked"] is False
    assert main(["--task-packet", str(packet), "--reconcile"]) == 0
    assert json.loads(capsys.readouterr().out) == report
    for args in (["--task-packet", str(packet), "--task-packet", str(packet)], ["--unit", "task"],
                 ["--task-packet", str(packet), "--native-events", "events.json"]):
        with pytest.raises(SystemExit) as exc:
            main([*args, "--reconcile"])
        assert exc.value.code == 2


@pytest.mark.parametrize("change", [(b'"stage": "first"', b'"stage": "gone"'),
                                    (b'"attempt_id": "', b'"attempt_id": "X')])
def test_reconcile_rejects_malformed_reservation(advance_flow, change):
    packet = interrupted_reservation(advance_flow, [advance_route("first")])
    state = packet.parent / "run-state.md"
    data = state.read_bytes()
    assert data.count(change[0]) == 1
    state.write_bytes(data.replace(*change))
    with pytest.raises(ValueError, match="malformed Run State advance reservation"):
        reconcile_report(packet)


def test_reconcile_reports_recorded_hold_and_cli(advance_flow, capsys):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    execute(lambda *_: {"status": "HOLD", "reason": "adapter needs input",
                        "evidence_ref": "fixture:held"}, approved)
    packet = state_path.parent / "task.md"
    report = reconcile_report(packet)
    assert report["held_count"] == 1 and report["reserved"] == []
    item = report["held"][0]
    assert item["stage"] == "first" and item["reason"] == "adapter needs input"
    assert item["evidence_ref"] == "fixture:held" and "finished_at" in item
    assert item["receipt"] == {"path": f"dispatch-{item['attempt_id']}.json", "state": "absent"}
    assert main(["--task-packet", str(packet), "--reconcile"]) == 0
    assert json.loads(capsys.readouterr().out) == report


def test_reconcile_keeps_reporting_a_recorded_hold_after_the_packet_changes(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    execute(lambda *_: {"status": "HOLD", "reason": "adapter needs input"}, approved)
    packet = state_path.parent / "task.md"
    packet.write_bytes(packet.read_bytes().replace(b'"stage": "first"', b'"stage": "renamed"'))
    report = reconcile_report(packet)
    assert report["packet_matches_ledger"] is False
    assert [(item["stage"], item["reason"]) for item in report["held"]] == [("first", "adapter needs input")]


def test_reconcile_reads_a_present_receipt_for_a_recorded_hold(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first")])
    execute(lambda *_: {"status": "HOLD", "reason": "adapter needs input"}, approved)
    packet = state_path.parent / "task.md"
    attempt_id = reconcile_report(packet)["held"][0]["attempt_id"]
    receipt = packet.parent / f"dispatch-{attempt_id}.json"
    receipt.write_text(json.dumps({"attempt_id": attempt_id, "status": "HOLD"}), encoding="utf-8")
    report = reconcile_report(packet)
    assert report["held"][0]["receipt"]["state"] == "present"
    assert report["held"][0]["receipt"]["status"] == "HOLD"
    assert report["reserved_count"] == 0 and report["capacity_blocked"] is False


def test_reconcile_lists_only_held_reservations(advance_flow):
    create, execute, state_path = advance_flow
    approved = create([advance_route("first"), advance_route("after", "first")])

    def first_completes(_task, route, _profile, _attempt_id):
        if route["stage"] == "first":
            return {"status": "COMPLETED", "evidence_ref": "fixture:done"}
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        execute(first_completes, approved)
    report = reconcile_report(state_path.parent / "task.md")
    assert [item["stage"] for item in report["reserved"]] == ["after"]
    assert report["reserved"][0]["dependents_blocked"] == []


def test_reconcile_lists_transitive_dependents_and_survives_deep_json(advance_flow, capsys):
    packet = interrupted_reservation(advance_flow, [advance_route("a"), advance_route("b", "a"),
                                                    advance_route("c", "b"), advance_route("d")])
    report = reconcile_report(packet)
    item = next(entry for entry in report["reserved"] if entry["stage"] == "a")
    assert item["dependents_blocked"] == ["b", "c"]
    receipt = packet.parent / item["receipt"]["path"]
    receipt.write_bytes(b"[" * 100000 + b"]" * 100000)
    assert next(entry for entry in reconcile_report(packet)["reserved"] if entry["stage"] == "a")["receipt"]["state"] == "unreadable"
    state = packet.parent / "run-state.md"
    state.write_bytes(state.read_bytes().replace(b'"dispatches": []', b'"dispatches": [], "deep": ' + b"[" * 100000 + b"]" * 100000, 1))
    with pytest.raises(SystemExit) as exc:
        main(["--task-packet", str(packet), "--reconcile"])
    assert exc.value.code == 2
    assert "RecursionError" in capsys.readouterr().err
