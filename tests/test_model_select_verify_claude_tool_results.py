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
