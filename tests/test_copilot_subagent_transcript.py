"""A Copilot session that used a subagent must still be able to close out.

The Copilot runtime writes a subagent's hook records into its parent's events.jsonl
with the subagent's own id as ``data.input.sessionId``. Observed 2026-12-24 in a native
VS Code session: the prepared closeout was refused with
COPILOT_TRANSCRIPT_SESSION_MISMATCH and the ownership lock stayed OWNED.

Only a subagent that this same transcript introduced earlier is accepted; any other
foreign session id is still refused.
"""
from __future__ import annotations

import pytest

from governance_tools import copilot_session_state as state
from tests.test_copilot_vscode_stop_closeout import (  # noqa: F401 - fixtures
    SID, copilot_home, owner, prepare, register, repo, start_vscode, stop, transcript,
)

SUB = "a3946bf7-35df-4572-bcd8-b3cbcc98e156"
NESTED = "b4057c08-46e0-4683-8ce9-c4dcdda9f267"
FOREIGN = "someone-else"
MISMATCH = "COPILOT_TRANSCRIPT_SESSION_MISMATCH"


def first(root):
    return {"type": "session.start",
            "data": {"sessionId": SID, "context": {"cwd": str(root), "gitRoot": str(root)}}}


def introduced(agent=SUB):
    return [{"type": "subagent.configured", "agentId": agent, "data": {"model": "m", "multiTurn": True}},
            {"type": "subagent.started", "agentId": agent, "data": {"toolCallId": "call_1"}}]


def prompt(root, agent=SUB, parent=SID, **changes):
    row = {"type": "hook.start", "agentId": agent, "data": {"hookType": "userPromptSubmitted", "input": {
        "sessionId": agent, "agentId": agent, "agentType": "general-purpose",
        "parentAgentId": parent, "cwd": str(root)}}}
    row["data"]["input"].update(changes)
    return row


def tool(root, agent=SUB):
    """preToolUse / postToolUse: only the record itself names the agent."""
    return {"type": "hook.start", "agentId": agent, "data": {"hookType": "preToolUse", "input": {
        "sessionId": agent, "cwd": str(root), "toolCalls": []}}}


def check(root, rows):
    register(SID)
    return state.validate_transcript(transcript(root, records=[first(root), *rows]), SID, root,
                                     expected_provider="github-copilot-vscode")


def refused(root, rows, code=MISMATCH):
    with pytest.raises(state.CopilotSessionStateError, match=code):
        check(root, rows)


def test_records_of_an_introduced_subagent_are_accepted(repo):
    check(repo, [*introduced(), prompt(repo), tool(repo)])


@pytest.mark.parametrize("kind", [0, 1])
def test_either_runtime_introduction_record_is_enough(repo, kind):
    check(repo, [introduced()[kind], tool(repo)])


def test_a_subagent_of_an_introduced_subagent_is_accepted(repo):
    check(repo, [*introduced(), *introduced(NESTED), prompt(repo, NESTED, parent=SUB), tool(repo, NESTED)])


def test_a_session_with_a_subagent_closes_out_on_stop(repo):
    prepare(repo, SID, session_start=start_vscode)
    path = transcript(repo, records=[first(repo), *introduced(), prompt(repo), tool(repo)])
    result = stop(repo, transcript_path=path)
    assert result["ok"] is True and result["closeout_status"] == "valid", result
    assert owner(repo)["state"] == "RELEASED"


def test_a_subagent_the_transcript_never_introduced_is_refused(repo):
    refused(repo, [prompt(repo), tool(repo)])


@pytest.mark.parametrize("kind", ["subagent.completed", "hook.end", "tool.execution_start"])
def test_only_a_runtime_introduction_record_introduces_a_subagent(repo, kind):
    refused(repo, [{"type": kind, "agentId": SUB, "data": {}}, tool(repo)])


def test_an_introduction_after_the_record_does_not_count(repo):
    refused(repo, [tool(repo), *introduced()])


def test_another_subagents_introduction_does_not_count(repo):
    refused(repo, [*introduced(NESTED), tool(repo)])


def test_a_foreign_session_is_refused_even_after_a_subagent_was_introduced(repo):
    refused(repo, [*introduced(), tool(repo), tool(repo, FOREIGN)])


@pytest.mark.parametrize("record_agent", [None, FOREIGN, NESTED])
def test_the_record_itself_must_name_the_same_subagent(repo, record_agent):
    row = tool(repo)
    if record_agent is None:
        del row["agentId"]
    else:
        row["agentId"] = record_agent
    refused(repo, [*introduced(), *introduced(NESTED), row])


@pytest.mark.parametrize("changes", [{"agentId": FOREIGN}, {"parentAgentId": FOREIGN}])
def test_contradicting_agent_links_are_refused(repo, changes):
    refused(repo, [*introduced(), prompt(repo, **changes)])


def test_only_hook_input_may_carry_a_subagent_id(repo):
    refused(repo, [*introduced(), {"type": "tool.execution_start", "agentId": SUB, "data": {"sessionId": SUB}}])


def test_a_subagent_in_another_directory_is_refused(repo, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    refused(repo, [*introduced(), tool(elsewhere)], "COPILOT_TRANSCRIPT_REPOSITORY_MISMATCH")
