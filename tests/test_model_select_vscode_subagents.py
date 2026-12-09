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
