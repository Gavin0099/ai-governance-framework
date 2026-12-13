"""O300 Batch 2 W09 spec: the Claude verifier reads current Claude Code transcripts.

Observed 2026-12-10 on this controller's own transcript: ``toolUseResult`` is a
dict for Agent results, but a list or a string for some other tools (counted
97 dict / 2 str / 1 list). verify_claude_session crashed with
AttributeError: 'list' object has no attribute 'get' at
model_select_verify_claude.py ``(line.get("toolUseResult") or {}).get("agentId")``,
so no Claude Code R2 evidence could be produced at all.

Specified behaviour: a ``toolUseResult`` that is not a dict contributes no
agent id and is otherwise ignored; Agent results that are dicts keep linking
exactly as before. No other change.
"""
from __future__ import annotations

import pytest

from governance_tools.model_select_verify_claude import verify_claude_session
from tests.test_model_select_verify_claude import asst, build, result_line, use_line


@pytest.mark.parametrize("other", [[{"type": "text", "text": "x"}], "plain text result", 7])
def test_non_dict_tool_results_are_ignored_and_agents_still_link(tmp_path, other):
    noise = result_line("toolu_other", None)
    noise["toolUseResult"] = other
    parent = [use_line("m1", [("toolu_1", {"model": "sonnet"})]), noise, result_line("toolu_1", "aaa")]
    path, sub = build(tmp_path, parent, {"aaa": [asst("a1", "claude-sonnet-5-5", agent="aaa")]},
                      {"aaa": "toolu_1"})
    agent, = verify_claude_session(path, sub)["agents"]
    assert agent["agent_id"] == "aaa" and agent["linked"] is True
    assert agent["effective_models"] == ["claude-sonnet-5-5"] and agent["model_matches_request"] is True


# W09 second observation (same transcript): sub-agent files now also hold
# records of type api-request, api-request-blob, api-request-shape and
# data-flow-records. They carry the agent's agentId and sessionId but no
# isSidechain key, so every sub-agent transcript was judged invalid and no
# agent linked. Spec: a line without an ``isSidechain`` key whose ``type`` is
# not "user", "assistant" or "attachment" is a telemetry record; it must still
# carry the same agentId and a compatible sessionId, and otherwise does not
# affect validity or usage. Conversation lines keep requiring isSidechain True.

@pytest.mark.parametrize("kind", ["api-request", "api-request-blob", "api-request-shape", "data-flow-records"])
def test_subagent_telemetry_records_without_sidechain_flag_keep_the_link(tmp_path, kind):
    record = {"type": kind, "agentId": "aaa", "sessionId": "S1"}
    parent = [use_line("m1", [("toolu_1", {"model": "sonnet"})]), result_line("toolu_1", "aaa")]
    path, sub = build(tmp_path, parent, {"aaa": [record, asst("a1", "claude-sonnet-5-5", agent="aaa"), record]},
                      {"aaa": "toolu_1"})
    agent, = verify_claude_session(path, sub)["agents"]
    assert agent["linked"] is True and agent["effective_models"] == ["claude-sonnet-5-5"]
    assert agent["calls"] == 1


def test_telemetry_record_of_another_agent_still_invalidates(tmp_path):
    record = {"type": "api-request", "agentId": "other", "sessionId": "S1"}
    parent = [use_line("m1", [("toolu_1", {"model": "sonnet"})]), result_line("toolu_1", "aaa")]
    path, sub = build(tmp_path, parent, {"aaa": [record, asst("a1", "claude-sonnet-5-5", agent="aaa")]},
                      {"aaa": "toolu_1"})
    agent, = verify_claude_session(path, sub)["agents"]
    assert agent["linked"] is False


def test_conversation_line_without_sidechain_flag_still_invalidates(tmp_path):
    line = asst("a1", "claude-sonnet-5-5", agent="aaa")
    del line["isSidechain"]
    parent = [use_line("m1", [("toolu_1", {"model": "sonnet"})]), result_line("toolu_1", "aaa")]
    path, sub = build(tmp_path, parent, {"aaa": [line]}, {"aaa": "toolu_1"})
    agent, = verify_claude_session(path, sub)["agents"]
    assert agent["linked"] is False
