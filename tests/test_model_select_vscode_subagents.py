from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path

import pytest

from governance_tools import model_select_dispatch as dispatch

# A real VS Code Agent Host session (2026-12-09, copilot 1.0.116): main agent on
# gemini-4-neon dispatched two parallel `task` sub-agents with explicit models,
# gemini-4-hydrogen and claude-haiku-5.5. Prompts, replies and local paths were
# removed; ids, models, turns and usage are as recorded. The verifier rejected
# it twice: sub-agent hook events carry the sub-agent's own sessionId, and the
# two sub-agents' turns interleave. Session identity checks must stay strict.

FIXTURE = Path(__file__).parent / "fixtures" / "copilot_vscode_subagents" / "events.jsonl"
SID = "c863b727-9e76-4d61-a521-2177755e52f5"
HAIKU = "ddc88841-f167-440c-9bcb-9a8c49598ac6"
HYDROGEN = "44cd8a84-ff02-460e-98d1-ab84e3c87f60"
HAIKU_CALL = "call_MXxsdm14ZHA2dXZtUTFaVk8wd3Y"
HYDROGEN_CALL = "call_MHxwVHphd09pVWlDRFMydXVUYXA"


def _events():
    return [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]


def _session(tmp_path, events=None):
    repo, state = tmp_path / "repo", tmp_path / "state"
    repo.mkdir()
    directory = state / SID
    directory.mkdir(parents=True)
    (directory / "workspace.yaml").write_text(f"id: {SID}\nclient_name: vscode-agent-host\n", encoding="utf-8")
    text = "\n".join(json.dumps(event, ensure_ascii=False) for event in (events or _events())) + "\n"
    (directory / "events.jsonl").write_text(text.replace("{REPO}", json.dumps(str(repo))[1:-1]), encoding="utf-8")
    return repo, state


def _telemetry(tmp_path, events=None, expected_profile=None):
    repo, state = _session(tmp_path, events)
    return dispatch._copilot_telemetry(repo, SID, provider="github-copilot-vscode",
                                      expected_profile=expected_profile, state_root=state)


def _hook(events, hook_type, agent):
    return next(event for event in events if event["type"] == "hook.start"
                and event["data"]["hookType"] == hook_type and event.get("agentId") == agent)


def test_parallel_subagents_are_attributed_with_requested_and_billed_models(tmp_path):
    result = _telemetry(tmp_path)

    assert result["effective_model"] == "gemini-4-neon"
    assert result["usage"]["nano_aiu"] == 25830799000
    agents = result["model_evidence"]["agents"]
    assert set(agents) == {"main", HAIKU, HYDROGEN}
    assert set(agents["main"]["models"]) == {"gemini-4-neon"}
    assert agents["main"]["models"]["gemini-4-neon"]["nano_aiu"] == 23396100000
    for agent_id, model, call, name, nano in (
            (HAIKU, "claude-haiku-5.5", HAIKU_CALL, "read-readme-first-line", 194734000),
            (HYDROGEN, "gemini-4-hydrogen", HYDROGEN_CALL, "list-root-files", 2239965000)):
        agent = agents[agent_id]
        assert set(agent["models"]) == {model} and agent["models"][model]["nano_aiu"] == nano
        assert agent["tool_call_id"] == call and agent["display_name"] == name
        assert agent["requested_model"] == model and agent["dispatched_model"] == model
        assert agent["selection_source"] == "explicit_override"
        assert agent["configured_effort"] == "low"
        assert agent["model_matches_request"] is True
    total = sum((Fraction(row["nano_aiu"]) for agent in agents.values() for row in agent["models"].values()),
                Fraction(0))
    assert total == 25830799000


def test_verifier_entry_accepts_the_session_with_its_envelope(tmp_path):
    repo, state = _session(tmp_path)
    envelope = repo / "artifacts/runtime/sessions" / SID / "session-envelope.json"
    envelope.parent.mkdir(parents=True)
    envelope.write_text(json.dumps({"session_id": SID, "provider": "github-copilot-vscode"}), encoding="utf-8")

    result = dispatch.verify_vscode_session_telemetry(repo, SID, copilot_state_root=state)

    assert result["verified"] is True and result["model_verified"] is True, result["reason"]
    assert set(result["model_evidence"]["agents"]) == {"main", HAIKU, HYDROGEN}


@pytest.mark.parametrize("change", ["foreign_session", "foreign_parent", "wrong_tool_call", "unbound_agent"])
def test_hook_events_from_outside_the_bound_subagents_are_still_rejected(tmp_path, change):
    events = _events()
    hook = _hook(events, "userPromptSubmitted", HAIKU)
    if change == "foreign_session":
        hook["data"]["input"]["sessionId"] = "0e0e0e0e-0000-4000-8000-000000000000"
    elif change == "foreign_parent":
        hook["data"]["input"]["parentAgentId"] = "0e0e0e0e-0000-4000-8000-000000000000"
    elif change == "wrong_tool_call":
        hook["data"]["parentToolCallId"] = HYDROGEN_CALL
    else:
        other = "0e0e0e0e-0000-4000-8000-000000000000"
        hook["agentId"] = other
        hook["data"]["input"]["sessionId"] = other
        hook["data"]["input"]["agentId"] = other

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_usage_from_an_unbound_agent_is_rejected(tmp_path):
    events = _events()
    record = next(event for event in events
                  if event["type"] == "session.usage_record" and event.get("agentId") == HAIKU)
    record["agentId"] = "0e0e0e0e-0000-4000-8000-000000000000"

    with pytest.raises(ValueError, match="vscode_native_turn_mismatch"):
        _telemetry(tmp_path, events)


def test_subagent_usage_cannot_claim_the_main_accounting_stream(tmp_path):
    events = _events()
    record = next(event for event in events
                  if event["type"] == "session.usage_record" and event.get("agentId") == HAIKU)
    record["data"]["usage"]["accounting"]["sourceSessionId"] = SID

    with pytest.raises(ValueError, match="vscode_native_call_mismatch"):
        _telemetry(tmp_path, events)


def test_usage_checkpoint_must_equal_the_attributed_calls(tmp_path):
    events = _events()
    checkpoint = next(event for event in events if event["type"] == "session.usage_checkpoint")
    checkpoint["data"]["totalNanoAiu"] += 1

    with pytest.raises(ValueError, match="vscode_native_usage_checkpoint_mismatch"):
        _telemetry(tmp_path, events)


def test_billed_model_that_differs_from_the_request_is_reported(tmp_path):
    events = _events()
    started = next(event for event in events
                   if event["type"] == "subagent.started" and event.get("agentId") == HAIKU)
    started["data"]["model"] = "gpt-6-luna"

    agent = _telemetry(tmp_path, events)["model_evidence"]["agents"][HAIKU]

    assert agent["requested_model"] == "gpt-6-luna"
    assert agent["model_matches_request"] is False


def test_without_an_explicit_override_the_request_stays_unknown(tmp_path):
    events = _events()
    started = next(event for event in events
                   if event["type"] == "subagent.started" and event.get("agentId") == HAIKU)
    started["data"]["modelSelectionSource"] = "inherited"

    agent = _telemetry(tmp_path, events)["model_evidence"]["agents"][HAIKU]

    assert agent["requested_model"] is None and agent["model_matches_request"] is None


def test_a_fixed_expected_profile_still_covers_every_agent(tmp_path):
    with pytest.raises(ValueError, match="copilot_profile_mismatch"):
        _telemetry(tmp_path, expected_profile="gemini-4-neon")


# Independent review of the first implementation (2026-12-09): a sub-agent's
# accounting stream must be tied to that sub-agent, a checkpoint must not pass
# unreconciled, and shutdown watermarks must cover every stream.

HAIKU_SOURCE = "e73ebe18-e98a-4330-b314-2e17c17f8251"


def _haiku_records(events):
    return [event for event in events if event["type"] == "session.usage_record" and event.get("agentId") == HAIKU]


def test_subagent_stream_must_match_the_native_session_of_its_own_tool_calls(tmp_path):
    events = _events()
    for record in _haiku_records(events):
        record["data"]["usage"]["accounting"]["sourceSessionId"] = "0e0e0e0e-0000-4000-8000-000000000000"

    with pytest.raises(ValueError, match="vscode_native_call_mismatch"):
        _telemetry(tmp_path, events)


def test_stream_binding_is_reported_and_stays_unknown_without_tool_evidence(tmp_path):
    agents = _telemetry(tmp_path)["model_evidence"]["agents"]
    assert agents[HAIKU]["accounting_source_bound"] is True
    assert agents[HYDROGEN]["accounting_source_bound"] is True

    events = _events()
    for event in events:
        if event["type"].startswith("tool.execution_") and event.get("agentId") == HAIKU:
            event["data"].pop("ownerNativeSessionId", None)
    (tmp_path / "unbound").mkdir()
    agents = _telemetry(tmp_path / "unbound", events)["model_evidence"]["agents"]
    assert agents[HAIKU]["accounting_source_bound"] is None


def test_checkpoint_cannot_pass_when_a_call_lacks_nano_aiu(tmp_path):
    events = _events()
    _haiku_records(events)[0]["data"]["usage"].pop("copilotUsage")

    with pytest.raises(ValueError, match="vscode_native_usage_checkpoint_unverifiable"):
        _telemetry(tmp_path, events)


def test_shutdown_watermarks_must_cover_every_accounting_stream():
    events = [{**event, "data": json.loads(json.dumps(event["data"]).replace("{REPO}", "x"))} for event in _events()]
    events.append({"type": "shutdown", "data": {}})
    events[-1] = {"type": "session.shutdown", "data": {"usageAccountingWatermarks": {SID: 2, HAIKU_SOURCE: 2}}}

    with pytest.raises(ValueError, match="vscode_native_usage_watermark_invalid"):
        dispatch._match_vscode_dispatch_usage(events, SID)


# Second independent review (2026-12-09): binding must respect event order,
# a sub-agent hook must name its own parent and task call whatever sessionId
# it carries, an agent has exactly one start, and a checkpointed session
# cannot hide a call without nano-AIU after the last checkpoint.


def _move_before_task_start(events, predicate):
    moved = next(event for event in events if predicate(event))
    events.remove(moved)
    task = next(i for i, event in enumerate(events) if event["type"] == "tool.execution_start"
                and event["data"].get("toolName") == "task")
    events.insert(task, moved)
    return events


def test_subagent_hook_before_its_start_is_rejected(tmp_path):
    events = _move_before_task_start(_events(), lambda e: e["type"] == "hook.start" and e.get("agentId") == HAIKU)

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_subagent_usage_before_its_start_is_rejected():
    events = _move_before_task_start(
        _events(), lambda e: e["type"] == "assistant.turn_start" and e.get("agentId") == HAIKU)

    with pytest.raises(ValueError, match="vscode_native_turn_mismatch"):
        dispatch._match_vscode_dispatch_usage(events, SID)


@pytest.mark.parametrize("field, value", [("parentAgentId", "0e0e0e0e-0000-4000-8000-000000000000"),
                                          ("agentId", HYDROGEN)])
def test_subagent_hook_with_main_session_id_still_checks_its_parent(tmp_path, field, value):
    events = _events()
    hook = _hook(events, "userPromptSubmitted", HAIKU)
    hook["data"]["input"]["sessionId"] = SID
    hook["data"]["input"][field] = value

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_a_second_start_for_the_same_agent_unbinds_it(tmp_path):
    events = _events()
    started = next(event for event in events
                   if event["type"] == "subagent.started" and event.get("agentId") == HAIKU)
    events.insert(events.index(started) + 1, {**started, "id": "duplicate-start",
                                              "data": {**started["data"], "model": "gpt-6-luna"}})

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_a_call_after_the_last_checkpoint_needs_nano_aiu(tmp_path):
    events = _events()
    checkpoint = next(event for event in events if event["type"] == "session.usage_checkpoint")
    last = [event for event in events if event["type"] == "session.usage_record"][-1]
    events.remove(checkpoint)
    checkpoint["data"]["totalNanoAiu"] -= last["data"]["usage"]["copilotUsage"]["totalNanoAiu"]
    events.insert(events.index(last), checkpoint)
    last["data"]["usage"].pop("copilotUsage")

    with pytest.raises(ValueError, match="vscode_native_usage_checkpoint_unverifiable"):
        _telemetry(tmp_path, events)


def test_a_repeated_completion_leaves_the_dispatched_model_unknown(tmp_path):
    events = _events()
    done = next(event for event in events
                if event["type"] == "subagent.completed" and event.get("agentId") == HAIKU)
    events.insert(events.index(done) + 1, {**done, "id": "duplicate-done",
                                           "data": {**done["data"], "firstDispatchedModel": "gpt-6-luna"}})

    agent = _telemetry(tmp_path, events)["model_evidence"]["agents"][HAIKU]

    assert agent["dispatched_model"] is None


# Third independent review (2026-12-09): an unbound agent cannot hide in a
# call-attributed session, and a total after the last checkpoint is unknown.


def test_an_event_from_an_unbound_agent_is_rejected(tmp_path):
    events = _events()
    task = next(i for i, event in enumerate(events) if event["type"] == "tool.execution_start"
                and event["data"].get("toolName") == "task")
    events.insert(task, {**events[task], "id": "foreign-tool", "agentId": "0e0e0e0e-0000-4000-8000-000000000000",
                         "data": {**events[task]["data"], "toolCallId": "call_foreign", "toolName": "view"}})

    with pytest.raises(ValueError, match="copilot_model_unattributed"):
        _telemetry(tmp_path, events)


def test_checkpoint_reconciliation_is_reported(tmp_path):
    assert _telemetry(tmp_path)["model_evidence"]["usage_checkpoint_reconciled"] is True


def test_calls_after_the_last_checkpoint_leave_the_total_unreconciled(tmp_path):
    events = _events()
    checkpoint = next(event for event in events if event["type"] == "session.usage_checkpoint")
    last = [event for event in events if event["type"] == "session.usage_record"][-1]
    events.remove(checkpoint)
    checkpoint["data"]["totalNanoAiu"] -= last["data"]["usage"]["copilotUsage"]["totalNanoAiu"]
    events.insert(events.index(last), checkpoint)

    result = _telemetry(tmp_path, events)

    assert result["usage"]["nano_aiu"] == 25830799000
    assert result["model_evidence"]["usage_checkpoint_reconciled"] is None


# Fourth independent review (2026-12-09): an agent id is read from every place
# the verifier recognizes it, not only the event's top level.

FOREIGN = "0e0e0e0e-0000-4000-8000-000000000000"


def test_a_hook_naming_its_agent_only_in_data_is_still_checked(tmp_path):
    events = _events()
    hook = _hook(events, "userPromptSubmitted", HAIKU)
    del hook["agentId"]
    hook["data"]["agentId"] = HAIKU
    hook["data"]["input"]["sessionId"] = SID
    hook["data"]["input"]["parentAgentId"] = FOREIGN

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_a_usage_record_naming_a_foreign_agent_in_usage_is_rejected(tmp_path):
    events = _events()
    main_record = next(event for event in events
                       if event["type"] == "session.usage_record" and "agentId" not in event)
    main_record["data"]["usage"]["agentId"] = FOREIGN

    with pytest.raises(ValueError, match="copilot_model_unattributed|vscode_native_turn_mismatch"):
        _telemetry(tmp_path, events)


def test_conflicting_agent_ids_on_one_event_are_rejected(tmp_path):
    events = _events()
    hook = _hook(events, "userPromptSubmitted", HAIKU)
    hook["data"]["agentId"] = HYDROGEN

    with pytest.raises(ValueError, match="copilot_model_unattributed"):
        _telemetry(tmp_path, events)


def test_a_main_hook_about_an_unbound_agent_is_rejected(tmp_path):
    events = _events()
    hook = next(event for event in events if event["type"] == "hook.start"
                and event["data"]["hookType"] == "subagentStart" and "agentId" not in event)
    hook["data"]["input"]["agentId"] = FOREIGN

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


# Fifth independent review (2026-12-09): a started sub-agent without usage
# records stays in the report with no billed model.


def test_a_started_subagent_without_usage_is_reported_as_unknown(tmp_path):
    events = _events()
    task = next(event for event in events if event["type"] == "tool.execution_start"
                and event["data"].get("toolName") == "task")
    started = next(event for event in events if event["type"] == "subagent.started")
    extra = "0f0f0f0f-0000-4000-8000-000000000000"
    position = events.index(started) + 1
    events[position:position] = [
        {**task, "id": "extra-task", "data": {**task["data"], "toolCallId": "call_extra"}},
        {**started, "id": "extra-start", "agentId": extra,
         "data": {**started["data"], "toolCallId": "call_extra", "model": "gpt-6-luna"}},
    ]

    agent = _telemetry(tmp_path, events)["model_evidence"]["agents"][extra]

    assert agent["models"] == {} and agent["requested_model"] == "gpt-6-luna"
    assert agent["model_matches_request"] is None and agent["accounting_source_bound"] is None


def test_subagent_tool_hooks_without_parent_agent_id_are_bound_by_their_task_call(tmp_path):
    # The recorded preToolUse/postToolUse hooks of a sub-agent carry no
    # parentAgentId; their parent is the main task call named in parentToolCallId.
    events = _events()
    hook = _hook(events, "preToolUse", HAIKU)
    assert "parentAgentId" not in hook["data"]["input"]
    hook["data"]["parentToolCallId"] = HYDROGEN_CALL

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


# Sixth independent review (2026-12-09).


def test_an_event_naming_main_and_a_subagent_is_rejected(tmp_path):
    events = _events()
    main_record = next(event for event in events
                       if event["type"] == "session.usage_record" and "agentId" not in event)
    main_record["agentId"] = "main"
    main_record["data"]["agentId"] = HAIKU

    with pytest.raises(ValueError, match="copilot_model_unattributed"):
        _telemetry(tmp_path, events)


def test_a_main_hook_about_a_subagent_must_name_main_as_parent(tmp_path):
    events = _events()
    hook = next(event for event in events if event["type"] == "hook.start"
                and event["data"]["hookType"] == "subagentStart" and "agentId" not in event)
    del hook["data"]["input"]["parentAgentId"]

    with pytest.raises(ValueError, match="copilot_event_session_mismatch"):
        _telemetry(tmp_path, events)


def test_a_subagent_without_usage_has_no_stream_binding(tmp_path):
    events = _events()
    task = next(event for event in events if event["type"] == "tool.execution_start"
                and event["data"].get("toolName") == "task")
    started = next(event for event in events if event["type"] == "subagent.started")
    tool = next(event for event in events if event["type"] == "tool.execution_start"
                and event.get("agentId") == HAIKU)
    extra = "0f0f0f0f-0000-4000-8000-000000000000"
    position = events.index(started) + 1
    events[position:position] = [
        {**task, "id": "extra-task", "data": {**task["data"], "toolCallId": "call_extra"}},
        {**started, "id": "extra-start", "agentId": extra, "data": {**started["data"], "toolCallId": "call_extra"}},
        {**tool, "id": "extra-tool", "agentId": extra,
         "data": {**tool["data"], "toolCallId": "call_extra_tool", "parentToolCallId": "call_extra",
                  "ownerNativeSessionId": "0f0f0f0f-1111-4000-8000-000000000000"}},
    ]

    agent = _telemetry(tmp_path, events)["model_evidence"]["agents"][extra]

    assert agent["models"] == {} and agent["accounting_source_bound"] is None
