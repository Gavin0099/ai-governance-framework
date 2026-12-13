"""F1: two latent identity defects in the VS Code Agent Host sub-agent verifier.

Rule 1: a toolCallId that appears on more than one main-agent ``task``
tool.execution_start is ambiguous. It must not bind any sub-agent, so a
sub-agent started with that id is unbound (its events and usage stay
unattributed and the verifier fails closed), as for any other unbound agent.

Rule 2: any non-string, non-None ``agentId`` (list, dict, int, bool) is an
attribution failure and raises ValueError("copilot_model_unattributed"),
never TypeError (an unhashable id must not escape the verifier's handling).
"""
from __future__ import annotations

import copy
import json

import pytest

from governance_tools import model_select_dispatch as dispatch
from tests.test_model_select_vscode_subagents import (
    HAIKU, HAIKU_CALL, HYDROGEN, HYDROGEN_CALL, SID, _events, _session, _telemetry)

BAD_IDS = [pytest.param(["x"], id="list"), pytest.param({"a": 1}, id="dict"),
           pytest.param(7, id="int"), pytest.param(True, id="bool")]


def _task_start(events, call):
    return next(e for e in events if e["type"] == "tool.execution_start"
                and e["data"].get("toolName") == "task" and e["data"]["toolCallId"] == call)


def _duplicated(call):
    events = _events()
    original = _task_start(events, call)
    clone = copy.deepcopy(original)
    if "id" in clone:
        clone["id"] = clone["id"] + "-dup"
    events.insert(events.index(original) + 1, clone)
    return events


def test_unique_task_call_ids_bind_both_subagents():
    assert dispatch._copilot_bound_subagents(_events()) == {HAIKU: HAIKU_CALL, HYDROGEN: HYDROGEN_CALL}


def test_duplicate_task_call_id_binds_no_subagent_with_that_id():
    bound = dispatch._copilot_bound_subagents(_duplicated(HYDROGEN_CALL))
    assert HYDROGEN not in bound
    assert bound == {HAIKU: HAIKU_CALL}


def test_duplicate_task_call_id_fails_closed_in_the_verifier(tmp_path):
    with pytest.raises(ValueError):
        _telemetry(tmp_path, _duplicated(HYDROGEN_CALL))


def test_duplicate_task_call_id_is_not_attributed_by_the_public_verifier(tmp_path):
    repo, state = _session(tmp_path, _duplicated(HYDROGEN_CALL))
    envelope = repo / "artifacts/runtime/sessions" / SID / "session-envelope.json"
    envelope.parent.mkdir(parents=True)
    envelope.write_text(json.dumps({"session_id": SID, "provider": "github-copilot-vscode"}), encoding="utf-8")
    result = dispatch.verify_vscode_session_telemetry(repo, SID, copilot_state_root=state)
    assert result["verified"] is False and result["model_verified"] is not True
    assert not str(result["reason"]).startswith("TypeError")


@pytest.mark.parametrize("bad", BAD_IDS)
def test_non_string_agent_id_raises_value_error_in_the_helper(bad):
    for where in ("event", "data", "usage"):
        event = {"type": "x", "data": {"usage": {}}}
        holder = event if where == "event" else event["data"] if where == "data" else event["data"]["usage"]
        holder["agentId"] = bad
        with pytest.raises(ValueError, match="copilot_model_unattributed"):
            dispatch._copilot_event_agent(event)


@pytest.mark.parametrize("bad", BAD_IDS)
def test_non_string_agent_id_is_a_value_error_at_the_verifier(tmp_path, bad):
    events = _events()
    next(e for e in events if e["type"] == "session.usage_record" and e.get("agentId") == HAIKU)["agentId"] = bad
    with pytest.raises(ValueError, match="copilot_model_unattributed"):
        _telemetry(tmp_path, events)


@pytest.mark.parametrize("bad", BAD_IDS)
def test_public_verifier_reports_value_error_not_type_error(tmp_path, bad):
    events = _events()
    next(e for e in events if e["type"] == "session.usage_record" and e.get("agentId") == HAIKU)["agentId"] = bad
    repo, state = _session(tmp_path, events)
    envelope = repo / "artifacts/runtime/sessions" / SID / "session-envelope.json"
    envelope.parent.mkdir(parents=True)
    envelope.write_text(json.dumps({"session_id": SID, "provider": "github-copilot-vscode"}), encoding="utf-8")
    result = dispatch.verify_vscode_session_telemetry(repo, SID, copilot_state_root=state)
    assert result["verified"] is False
    assert str(result["reason"]).startswith("ValueError: copilot_model_unattributed")


def test_none_and_main_agent_ids_still_mean_main():
    assert dispatch._copilot_event_agent({"data": {}}) is None
    assert dispatch._copilot_event_agent({"agentId": "main", "data": {}}) is None
