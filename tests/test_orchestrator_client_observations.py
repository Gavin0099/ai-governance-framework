"""Native event shape and correlation controls without a client session."""

from copy import deepcopy

import pytest

from governance_tools.orchestrator_client_observations import client_observation


STARTED = "2026-11-30T12:00:00Z"
EVENT_TIME = "2026-11-30T12:00:01Z"
OBSERVED = "2026-11-30T12:00:02Z"
EVENT_ID = "00112233-4455-4677-8899-aabbccddeeff"
SESSION_ID = "11223344-5566-4788-99aa-bbccddeeff00"
TOOL_ID = "toolu_review"


def invocation(platform, role):
    return {
        "platform": platform, "role": role, "started_at": STARTED,
        "native_session_id": SESSION_ID, "native_event_id": EVENT_ID,
        "native_message_id": "msg_response" if platform == "claude_code" else None,
        "native_parent_tool_use_id": TOOL_ID if role != "main" else None,
        "native_agent_id": "agent-review-1" if role != "main" else None,
        "requested_model": "auto", "requested_effort": "high",
    }


def claude_record(role="main"):
    return {
        "platform": "claude_code", "role": role, "observed_at": OBSERVED,
        "event": {
            "type": "assistant", "uuid": EVENT_ID, "session_id": SESSION_ID,
            "timestamp": EVENT_TIME, "parent_tool_use_id": TOOL_ID if role != "main" else None,
            "message": {"id": "msg_response", "role": "assistant", "type": "message",
                        "model": "claude-sonnet-5", "content": []},
        },
    }


def copilot_record(platform="copilot_cli", role="main"):
    usage = {"id": EVENT_ID, "timestamp": EVENT_TIME, "parentId": "previous-event",
             "ephemeral": True, "type": "assistant.usage",
             "data": {"model": "gpt-6-luna", "reasoningEffort": "medium"}}
    if role != "main":
        usage["agentId"] = "agent-review-1"
        usage["data"]["initiator"] = "sub-agent"
    return {
        "platform": platform, "role": role, "observed_at": OBSERVED,
        "event": {"jsonrpc": "2.0", "method": "session.event",
                  "params": {"sessionId": SESSION_ID, "event": usage}},
    }


@pytest.mark.parametrize("role", ["main", "reviewer"])
def test_claude_accepts_bound_provider_assistant_message(role):
    assert client_observation(claude_record(role), invocation("claude_code", role)) == (
        "claude-sonnet-5", None,
    )


@pytest.mark.parametrize("changes", [
    {"type": "system", "subtype": "init", "model": "claude-sonnet-5"},
    {"type": "user"}, {"session_id": "another-session"}, {"uuid": "other-event"},
    {"parent_tool_use_id": None}, {"parent_tool_use_id": "toolu_wrong_child"},
    {"error": "authentication_failed"}, {"aborted": True}, {"isSynthetic": True},
    {"usage_report": {"session": {"total_cost_usd": 1}}},
    {"timestamp": "2026-11-30T11:59:59Z"}, {"timestamp": "2026-11-30T12:00:03Z"},
])
def test_claude_rejects_unbound_non_response_and_synthetic_events(changes):
    record = claude_record("reviewer")
    record["event"].update(changes)
    assert client_observation(record, invocation("claude_code", "reviewer")) == (None, None)


@pytest.mark.parametrize("changes", [
    {"id": "msg_other_call"}, {"role": "user"}, {"type": "thinking"},
    {"model": "<synthetic>"}, {"model": "UNKNOWN"}, {"model": None},
])
def test_claude_requires_the_actual_provider_message_and_model(changes):
    record = claude_record()
    record["event"]["message"].update(changes)
    assert client_observation(record, invocation("claude_code", "main")) == (None, None)


@pytest.mark.parametrize("platform", ["copilot_cli", "vscode_copilot"])
@pytest.mark.parametrize("role", ["main", "reviewer"])
def test_copilot_accepts_bound_per_call_usage(platform, role):
    assert client_observation(copilot_record(platform, role), invocation(platform, role)) == (
        "gpt-6-luna", "medium",
    )


@pytest.mark.parametrize("changes", [
    {"agentId": "agent-review-2"}, {"agentId": None}, {"id": "other-event"},
    {"type": "session.usage"}, {"type": "assistant.message"},
    {"timestamp": "2026-11-30T11:59:59Z"}, {"timestamp": "not a timestamp"}, {"ephemeral": False},
])
def test_copilot_rejects_another_agent_event_or_aggregate_usage(changes):
    record = copilot_record(role="reviewer")
    record["event"]["params"]["event"].update(changes)
    assert client_observation(record, invocation("copilot_cli", "reviewer")) == (None, None)


def test_copilot_rejects_other_session_and_conflicting_parent_dispatch():
    expected = invocation("copilot_cli", "reviewer")
    record = copilot_record(role="reviewer")
    conflicting = deepcopy(record)
    conflicting["event"]["params"]["event"]["data"]["parentToolCallId"] = "toolu_other"
    assert client_observation(conflicting, expected) == (None, None)
    conflicting["event"]["params"]["event"]["data"].update(parentToolCallId=TOOL_ID, initiator="main-agent")
    assert client_observation(conflicting, expected) == (None, None)
    record["event"]["params"]["sessionId"] = "another-session"
    assert client_observation(record, expected) == (None, None)


@pytest.mark.parametrize("field,value", [("initiator", "sub-agent"), ("parentToolCallId", TOOL_ID)])
def test_copilot_main_ignores_a_child_event_without_agent_id(field, value):
    record = copilot_record()
    record["event"]["params"]["event"]["data"][field] = value
    assert client_observation(record, invocation("copilot_cli", "main")) == (None, None)


@pytest.mark.parametrize("effort", [None, "unsupported", ["high"]])
def test_copilot_does_not_infer_effort_from_request_or_reasoning_tokens(effort):
    record = copilot_record()
    usage = record["event"]["params"]["event"]["data"]
    usage.update(reasoningEffort=effort, reasoningTokens=124)
    assert client_observation(record, invocation("copilot_cli", "main")) == ("gpt-6-luna", None)


def test_matching_outer_role_and_nonsynthetic_source_are_required():
    expected = invocation("copilot_cli", "main")
    record = copilot_record()
    assert client_observation({**record, "role": "reviewer"}, expected) == (None, None)
    assert client_observation({**record, "synthetic": True}, expected) == (None, None)
