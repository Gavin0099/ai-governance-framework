"""Specification (W05, #401 Model Select): verify Claude Code native sub-agent
model and usage from on-disk transcripts.  Future module:
``governance_tools/model_select_verify_claude.py`` (not written yet; these
tests are expected to fail with ImportError until it exists).

On-disk layout (observed in a real Claude Code session, see fixture):

    <dir>/<session>.jsonl                      parent transcript
    <dir>/<session>/subagents/agent-<id>.jsonl sub-agent transcript
    <dir>/<session>/subagents/agent-<id>.meta.json  {toolUseId, model, ...}

Linkage evidence (two independent paths; both are native fields):
  1. parent assistant line: message.content[] tool_use {name: "Agent"|"Task",
     id: toolu_X, input.model?, input.subagent_type?}
  2. parent user line: message.content[] tool_result {tool_use_id: toolu_X}
     and top-level ``toolUseResult.agentId`` = <id>
  3. sub-agent transcript: every line carries ``agentId`` = <id>,
     ``isSidechain`` true and the parent's ``sessionId``; file name is
     ``agent-<id>.jsonl``
  4. ``agent-<id>.meta.json`` carries ``toolUseId`` = toolu_X.

Contract of ``verify_claude_session(transcript_path, subagent_dir=None)``:

* ``subagent_dir`` default: ``<transcript parent>/<transcript stem>/subagents``.
  A missing directory means no sub-agent transcripts (all agents unlinked).
* Calls are assistant lines; one call per ``message.id`` (a response is
  written as several lines, one per content block, all with identical usage).
* usage dict has exactly the keys input_tokens, cache_creation_input_tokens,
  cache_read_input_tokens, output_tokens.  A key is the sum over the deduped
  calls; it is None (never 0) when any call lacks that field or there are no
  calls.  Totals sum main + every agent; a key is None if any contributor is
  None (an unlinked agent contributes None).
* Result::

    {"main": {"models": {model: usage}, "calls": int},
     "agents": [{tool_use_id, agent_id, subagent_type, requested_model,
                 effective_models (sorted list or None), model_matches_request,
                 usage, calls, linked}],
     "unattributed": [agent_id, ...],           # sorted
     "totals": {"usage": usage, "calls": int|None},
     "reconciled": True | None}

* ``requested_model`` is Agent ``input.model`` when it is a concrete model
  (absent, or auto/default/inherit/unknown/synthetic, ie not concrete, ->
  None).  ``subagent_type`` is ``input.subagent_type`` or None.
* ``model_matches_request``: None when requested_model is None or the agent has
  no calls/is unlinked; else True iff effective set == {requested} where an
  alias sonnet/haiku/opus (case-insensitive) matches a model of that family:
  ``claude-<family>-...`` or ``claude-<digits>-...-<family>-...`` (e.g.
  ``claude-3-5-sonnet-20241022``).  A non-alias request needs exact equality.
  An empty/mixed effective set containing any other model is False.
* Binding: a sub-agent transcript binds to an Agent tool_use when every
  available native link agrees: parent ``toolUseResult.agentId`` for that
  tool_use id == transcript agentId, and meta ``toolUseId`` (when meta exists)
  == that tool_use id, and transcript sessionId (when present) == parent
  sessionId.  At least one link must exist.  Any disagreement, or one
  transcript claimed by two tool_uses, or two transcripts claimed by one
  tool_use, means NOT bound: the agent has linked False, agent_id None unless
  the parent result stated it (then it is kept), effective_models/usage/calls
  /model_matches_request None.  Never guess by order, time or model.
* ``unattributed``: agent ids of transcripts bound to no Agent tool_use.
* ``reconciled``: True only when there is at least one Agent call and every
  one is linked, else None (never False).
* CLI: ``python -m governance_tools.model_select_verify_claude TRANSCRIPT
  [--subagent-dir DIR] [--format json|human]``; json (default) prints the
  result dict; human prints one line per agent with UNKNOWN for None values
  and a ``reconciled`` line.  Exit 0 on a produced report, 2 when the
  transcript is missing/unreadable.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools.model_select_verify_claude import verify_claude_session

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "claude_subagents"
KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")

HAIKU = ("toolu_01VMDEdneLtEPXEBGPeZ1uTU", "ae51f45078817f368")
OPUS = ("toolu_013JjmNgXVp5SuAUmqgWhjCG", "a72c70e98b9385a69")
SONNET = ("toolu_01KHbGXXdhVcJQKBSz9XXxCz", "a06e1fd5dec1999e9")
INHERIT = ("toolu_01UqmRCdp5JbTHk1Q9YuTzVn", "a5a392185c3ff77e8")

AGENT_USAGE = {
    "a06e1fd5dec1999e9": (6, 39833, 156528, 8215),
    "a5a392185c3ff77e8": (6, 72169, 132992, 2626),
    "a72c70e98b9385a69": (6, 70388, 130920, 3916),
    "ae51f45078817f368": (6, 70224, 129111, 2294),
}
MAIN_USAGE = (6, 6036, 545897, 10809)


def usage(t):
    return dict(zip(KEYS, t))


def by_tool(report):
    return {a["tool_use_id"]: a for a in report["agents"]}


# ---------------------------------------------------------------- real fixture

@pytest.fixture(scope="module")
def real():
    return verify_claude_session(FIX / "parent.jsonl", FIX / "subagents")


def test_real_main_usage_deduped_by_message_id(real):
    # two Agent tool_use lines share one parent message id -> counted once
    assert real["main"] == {"models": {"claude-opus-5-5": usage(MAIN_USAGE)}, "calls": 3}


def test_real_requested_vs_effective_per_agent(real):
    agents = by_tool(real)
    assert len(agents) == 4
    expect = {
        SONNET: ("sonnet", "general-purpose", ["claude-sonnet-5-5"]),
        OPUS: ("opus", "general-purpose", ["claude-opus-5-5"]),
        HAIKU: ("haiku", "general-purpose", ["claude-haiku-5-5"]),
        INHERIT: (None, None, ["claude-opus-5-5"]),
    }
    for (tool, aid), (req, stype, eff) in expect.items():
        a = agents[tool]
        assert a["agent_id"] == aid and a["linked"] is True
        assert a["requested_model"] == req
        assert a["subagent_type"] == stype
        assert a["effective_models"] == eff
        assert a["calls"] == 3
        assert a["usage"] == usage(AGENT_USAGE[aid])
    # alias family match is True; nothing requested -> None, never True/False
    assert agents[SONNET[0]]["model_matches_request"] is True
    assert agents[OPUS[0]]["model_matches_request"] is True
    assert agents[HAIKU[0]]["model_matches_request"] is True
    assert agents[INHERIT[0]]["model_matches_request"] is None


def test_real_totals_and_reconciled(real):
    total = {k: MAIN_USAGE[i] + sum(v[i] for v in AGENT_USAGE.values()) for i, k in enumerate(KEYS)}
    assert real["totals"] == {"usage": total, "calls": 3 + 4 * 3}
    assert real["unattributed"] == []
    assert real["reconciled"] is True


def test_default_subagent_dir_is_stem_directory(tmp_path):
    (tmp_path / "sess").mkdir()
    (tmp_path / "sess" / "subagents").mkdir()
    for p in FIX.joinpath("subagents").iterdir():
        (tmp_path / "sess" / "subagents" / p.name).write_bytes(p.read_bytes())
    (tmp_path / "sess.jsonl").write_bytes((FIX / "parent.jsonl").read_bytes())
    assert verify_claude_session(tmp_path / "sess.jsonl")["reconciled"] is True


# ------------------------------------------------------------ synthetic builders

def asst(mid, model="claude-sonnet-5-5", u=(1, 2, 3, 4), agent=None, sess="S1", block="text"):
    d = {"type": "assistant", "isSidechain": agent is not None, "sessionId": sess,
         "message": {"id": mid, "model": model, "content": [{"type": block}]}}
    if u is not None:
        d["message"]["usage"] = usage(u) if isinstance(u, tuple) else u
    if agent:
        d["agentId"] = agent
    return d


def use_line(mid, tools, model="claude-opus-5-5", sess="S1"):
    return {"type": "assistant", "isSidechain": False, "sessionId": sess,
            "message": {"id": mid, "model": model, "usage": usage((1, 1, 1, 1)),
                        "content": [{"type": "tool_use", "id": t, "name": "Agent", "input": i}
                                    for t, i in tools]}}


def result_line(tool, agent):
    d = {"type": "user", "isSidechain": False, "sessionId": "S1",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool}]}}
    if agent:
        d["toolUseResult"] = {"agentId": agent, "status": "async_launched"}
    return d


def build(tmp_path, parent, agents, metas=None):
    """agents: {agent_id: [lines]}; metas: {agent_id: toolUseId}"""
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "p.jsonl").write_text("".join(json.dumps(x) + "\n" for x in parent), encoding="utf8")
    for aid, lines in agents.items():
        (sub / f"agent-{aid}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf8")
    for aid, tool in (metas or {}).items():
        (sub / f"agent-{aid}.meta.json").write_text(json.dumps({"toolUseId": tool}), encoding="utf8")
    return tmp_path / "p.jsonl", sub


def one_agent(tmp_path, requested, effective, tool="toolu_1", aid="aaa"):
    inp = {} if requested is None else {"model": requested}
    p, s = build(tmp_path, [use_line("m1", [(tool, inp)]), result_line(tool, aid)],
                 {aid: [asst("a1", effective, agent=aid)]}, {aid: tool})
    return verify_claude_session(p, s)["agents"][0]


# ------------------------------------------------------------ alias / mismatch

@pytest.mark.parametrize("requested,effective", [
    ("sonnet", "claude-sonnet-5-5"), ("Haiku", "claude-haiku-5-5"), ("OPUS", "claude-opus-5-5"),
    ("sonnet", "claude-3-5-sonnet-20241022"), ("claude-opus-5-5", "claude-opus-5-5"),
])
def test_alias_family_and_exact_match(tmp_path, requested, effective):
    a = one_agent(tmp_path, requested, effective)
    assert a["model_matches_request"] is True
    assert a["effective_models"] == [effective]


@pytest.mark.parametrize("requested,effective", [
    ("sonnet", "claude-opus-5-5"), ("haiku", "claude-sonnet-5-5"),
    ("claude-opus-5-5", "claude-opus-4-1"),
])
def test_mismatch_is_false(tmp_path, requested, effective):
    assert one_agent(tmp_path, requested, effective)["model_matches_request"] is False


def test_mixed_effective_models_do_not_match(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "sonnet"})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", "claude-sonnet-5-5", agent="aaa"),
                          asst("a2", "claude-opus-5-5", agent="aaa")]}, {"aaa": "t1"})
    a = verify_claude_session(p, s)["agents"][0]
    assert a["effective_models"] == ["claude-opus-5-5", "claude-sonnet-5-5"]
    assert a["model_matches_request"] is False


@pytest.mark.parametrize("requested", [None, "inherit", "auto", "default"])
def test_non_concrete_request_is_none(tmp_path, requested):
    a = one_agent(tmp_path, requested, "claude-sonnet-5-5")
    assert a["requested_model"] is None and a["model_matches_request"] is None


# --------------------------------------------------------------- binding rules

def test_task_tool_name_and_subagent_type(tmp_path):
    line = use_line("m1", [("t1", {"model": "sonnet", "subagent_type": "Explore"})])
    line["message"]["content"][0]["name"] = "Task"
    p, s = build(tmp_path, [line, result_line("t1", "aaa")], {"aaa": [asst("a1", agent="aaa")]}, {"aaa": "t1"})
    a = verify_claude_session(p, s)["agents"][0]
    assert a["subagent_type"] == "Explore" and a["linked"] is True


def test_no_transcript_found_is_unlinked_unknown(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "sonnet"})]), result_line("t1", "aaa")], {})
    r = verify_claude_session(p, s)
    a = r["agents"][0]
    assert a["linked"] is False and a["agent_id"] == "aaa"  # stated by parent result
    for k in ("effective_models", "usage", "calls", "model_matches_request"):
        assert a[k] is None
    assert r["reconciled"] is None
    assert all(v is None for v in r["totals"]["usage"].values())
    assert r["totals"]["calls"] is None


def test_missing_subagent_dir_is_unlinked(tmp_path):
    p, _ = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")], {})
    r = verify_claude_session(p, tmp_path / "nope")
    assert r["agents"][0]["linked"] is False and r["reconciled"] is None


def test_meta_only_binding_without_parent_result(tmp_path):
    # background agent whose result has not been written yet
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "haiku"})])],
                 {"aaa": [asst("a1", "claude-haiku-5-5", agent="aaa")]}, {"aaa": "t1"})
    a = verify_claude_session(p, s)["agents"][0]
    assert a["linked"] is True and a["agent_id"] == "aaa" and a["model_matches_request"] is True


def test_result_only_binding_without_meta(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="aaa")]})
    assert verify_claude_session(p, s)["agents"][0]["linked"] is True


def test_conflicting_links_do_not_bind(tmp_path):
    # parent result says aaa, meta of aaa points at another tool_use
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "sonnet"}), ("t2", {})]),
                            result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="aaa")]}, {"aaa": "t2"})
    r = verify_claude_session(p, s)
    assert [a["linked"] for a in r["agents"]] == [False, False]
    assert r["unattributed"] == ["aaa"]
    assert r["reconciled"] is None
    assert all(a["usage"] is None and a["effective_models"] is None for a in r["agents"])


def test_two_tool_uses_claim_one_transcript(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {}), ("t2", {})]),
                            result_line("t1", "aaa"), result_line("t2", "aaa")],
                 {"aaa": [asst("a1", agent="aaa")]})
    r = verify_claude_session(p, s)
    assert [a["linked"] for a in r["agents"]] == [False, False]
    assert r["reconciled"] is None


def test_two_transcripts_claim_one_tool_use(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="aaa")], "bbb": [asst("b1", agent="bbb")]},
                 {"aaa": "t1", "bbb": "t1"})
    r = verify_claude_session(p, s)
    assert r["agents"][0]["linked"] is False
    assert r["agents"][0]["usage"] is None
    assert r["unattributed"] == ["aaa", "bbb"]
    assert r["reconciled"] is None


def test_other_session_transcript_is_not_bound(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="aaa", sess="OTHER")]}, {"aaa": "t1"})
    r = verify_claude_session(p, s)
    assert r["agents"][0]["linked"] is False and r["unattributed"] == ["aaa"]


def test_transcript_agent_id_must_match_file_and_lines(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="zzz")]}, {"aaa": "t1"})
    assert verify_claude_session(p, s)["agents"][0]["linked"] is False


def test_unattributed_transcript_is_reported_not_counted(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")],
                 {"aaa": [asst("a1", agent="aaa", u=(1, 1, 1, 1))],
                  "ccc": [asst("c1", agent="ccc", u=(9, 9, 9, 9))]}, {"aaa": "t1"})
    r = verify_claude_session(p, s)
    assert r["unattributed"] == ["ccc"] and r["reconciled"] is True
    assert r["totals"]["usage"]["input_tokens"] == 1 + 1  # main 1 + aaa 1, not ccc


def test_no_agent_calls_is_not_reconciled(tmp_path):
    p, s = build(tmp_path, [asst("m1", "claude-opus-5-5", agent=None)], {})
    r = verify_claude_session(p, s)
    assert r["agents"] == [] and r["reconciled"] is None
    assert r["main"]["calls"] == 1


# ------------------------------------------------------- dedupe / missing usage

def test_duplicate_message_id_counted_once(tmp_path):
    lines = [asst("a1", agent="aaa", u=(2, 10, 20, 5), block="thinking"),
             asst("a1", agent="aaa", u=(2, 10, 20, 5), block="tool_use"),
             asst("a2", agent="aaa", u=(1, 1, 1, 1))]
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")], {"aaa": lines}, {"aaa": "t1"})
    a = verify_claude_session(p, s)["agents"][0]
    assert a["calls"] == 2
    assert a["usage"] == usage((3, 11, 21, 6))


def test_missing_usage_is_none_not_zero(tmp_path):
    lines = [asst("a1", agent="aaa", u=(2, 10, 20, 5)), asst("a2", agent="aaa", u=None)]
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")], {"aaa": lines}, {"aaa": "t1"})
    r = verify_claude_session(p, s)
    a = r["agents"][0]
    assert a["calls"] == 2 and a["effective_models"] == ["claude-sonnet-5-5"]
    assert a["usage"] == {k: None for k in KEYS}
    assert all(v is None for v in r["totals"]["usage"].values())


def test_partially_missing_usage_field_is_none_only_for_that_field(tmp_path):
    partial = {"input_tokens": 3, "output_tokens": 4}
    lines = [asst("a1", agent="aaa", u=(1, 1, 1, 1)), asst("a2", agent="aaa", u=partial)]
    p, s = build(tmp_path, [use_line("m1", [("t1", {})]), result_line("t1", "aaa")], {"aaa": lines}, {"aaa": "t1"})
    u = verify_claude_session(p, s)["agents"][0]["usage"]
    assert u == {"input_tokens": 4, "cache_creation_input_tokens": None,
                 "cache_read_input_tokens": None, "output_tokens": 5}


def test_agent_with_no_calls_has_none_usage_and_match(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "sonnet"})]), result_line("t1", "aaa")],
                 {"aaa": [{"type": "user", "agentId": "aaa", "isSidechain": True, "sessionId": "S1"}]},
                 {"aaa": "t1"})
    a = verify_claude_session(p, s)["agents"][0]
    assert a["linked"] is True and a["calls"] == 0
    assert a["effective_models"] == [] and a["usage"] == {k: None for k in KEYS}
    assert a["model_matches_request"] is None


# ------------------------------------------------------------------------ CLI

def run_cli(*args):
    return subprocess.run([sys.executable, "-X", "utf8", "-m", "governance_tools.model_select_verify_claude", *args],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf8")


def test_cli_json_matches_function(real):
    r = run_cli(str(FIX / "parent.jsonl"), "--subagent-dir", str(FIX / "subagents"), "--format", "json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == json.loads(json.dumps(real))


def test_cli_default_format_is_json():
    r = run_cli(str(FIX / "parent.jsonl"), "--subagent-dir", str(FIX / "subagents"))
    assert r.returncode == 0 and json.loads(r.stdout)["reconciled"] is True


def test_cli_human_lists_agents_and_unknowns(tmp_path):
    p, s = build(tmp_path, [use_line("m1", [("t1", {"model": "sonnet"})]), result_line("t1", "aaa")], {})
    r = run_cli(str(p), "--subagent-dir", str(s), "--format", "human")
    assert r.returncode == 0, r.stderr
    assert "t1" in r.stdout and "sonnet" in r.stdout
    assert "UNKNOWN" in r.stdout and "reconciled" in r.stdout


def test_cli_human_real_fixture():
    r = run_cli(str(FIX / "parent.jsonl"), "--subagent-dir", str(FIX / "subagents"), "--format", "human")
    assert r.returncode == 0
    for needle in ("claude-haiku-5-5", "claude-sonnet-5-5", "a72c70e98b9385a69", "reconciled"):
        assert needle in r.stdout


def test_cli_missing_transcript_exits_2(tmp_path):
    r = run_cli(str(tmp_path / "missing.jsonl"))
    assert r.returncode == 2
