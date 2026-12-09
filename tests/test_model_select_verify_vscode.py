from __future__ import annotations

import json

from governance_tools import model_select_dispatch as dispatch
from governance_tools import model_select_verify_vscode as cli

# The VS Code verifier already exists as a function, but nothing calls it and
# no command line reaches it, so a dispatched VS Code session is never checked
# for the model it really used. This entry only forwards to that function.


def test_entry_forwards_to_the_existing_verifier_and_prints_its_result(monkeypatch, tmp_path, capsys):
    seen = {}

    def verifier(repo_root, session_id, *, expected_profile=None, copilot_state_root=None):
        seen.update(repo_root=repo_root, session_id=session_id, expected_profile=expected_profile,
                    copilot_state_root=copilot_state_root)
        return {"verified": True, "model_verified": True, "effective_model": "gemini-4-hydrogen",
                "usage": {"input_tokens": 10}, "reason": None}

    monkeypatch.setattr(dispatch, "verify_vscode_session_telemetry", verifier)
    out = tmp_path / "result.json"
    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123",
                     "--expected-profile", "gemini-4-hydrogen", "--copilot-state-root", str(tmp_path / "state"),
                     "--out", str(out)])

    assert code == 0
    assert seen == {"repo_root": tmp_path, "session_id": "abc-123", "expected_profile": "gemini-4-hydrogen",
                    "copilot_state_root": tmp_path / "state"}
    printed = json.loads(capsys.readouterr().out)
    assert printed["effective_model"] == "gemini-4-hydrogen" and printed["verified"] is True
    assert json.loads(out.read_text(encoding="utf-8")) == printed


def test_unverified_session_exits_nonzero_and_keeps_the_reason(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(dispatch, "verify_vscode_session_telemetry",
                        lambda *args, **kwargs: {"verified": False, "model_verified": False,
                                                 "effective_model": None, "usage": {}, "reason": "ValueError: x"})

    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123"])

    assert code == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "ValueError: x"


def test_missing_envelope_is_reported_by_the_real_verifier(tmp_path, capsys):
    code = cli.main(["--repo-root", str(tmp_path), "--session-id", "abc-123"])

    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["verified"] is False and result["model_verified"] is False
    assert result["effective_model"] is None and result["reason"]


# Native VS Code chat sub-agents are not in ~/.copilot/session-state, so the
# verifier above cannot see them. VS Code writes each chat to
# workspaceStorage/<ws>/chatSessions/<sid>.jsonl as a snapshot (kind 0) then
# mutations: kind 1 sets k to v (no v clears it), kind 2 appends v at k after
# truncating to i (no v only truncates). Each runSubagent call records the
# model VS Code dispatched; only main requests carry a server resolvedModel.

def _write_chat(path, lines):
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
    return path


def _subagent(agent, model_id, name):
    return {"kind": "toolInvocationSerialized", "toolId": "runSubagent", "toolCallId": f"call-{agent}",
            "toolSpecificData": {"kind": "subagent", "agentName": agent, "description": "d", "prompt": "secret",
                                 "modelId": model_id, "modelName": name}}


def _chat(tmp_path, sub_models, *, resolved="gemini-4-neon"):
    request = {"requestId": "r0", "modelId": "copilot/gemini-4-neon", "response": []}
    return _write_chat(tmp_path / "s1.jsonl", [
        {"kind": 0, "v": {"sessionId": "s1", "requests": [], "inputState": {"modelConfiguration": {"x": 1}}}},
        {"kind": 2, "k": ["requests"], "v": [request]},
        {"kind": 2, "k": ["requests", 0, "response"], "v": [{"kind": "markdownContent", "value": "draft"}]},
        {"kind": 2, "k": ["requests", 0, "response"], "i": 0},
        {"kind": 2, "k": ["requests", 0, "response"],
         "v": [_subagent(f"a{n}", model_id, name) for n, (model_id, name) in enumerate(sub_models)]},
        {"kind": 1, "k": ["inputState", "modelConfiguration"]},
        {"kind": 1, "k": ["requests", 0, "promptTokens"], "v": 1200},
        {"kind": 1, "k": ["requests", 0, "completionTokens"], "v": 80},
        {"kind": 1, "k": ["requests", 0, "copilotCredits"], "v": 4.5},
        {"kind": 1, "k": ["requests", 0, "result"],
         "v": {"metadata": {"resolvedModel": resolved}} if resolved else {"metadata": {}}},
    ])


def test_chat_session_reports_requests_and_subagent_host_models(tmp_path):
    path = _chat(tmp_path, [("copilot/gemini-4-hydrogen", "Gemini 4 Hydrogen")])

    result = dispatch.read_vscode_chat_session(path, expected_profile="gemini-4-hydrogen")

    assert result["source"] == "vscode_chat_session" and result["session_id"] == "s1"
    assert result["requests"] == [{"index": 0, "requested_model": "copilot/gemini-4-neon",
                                   "resolved_model": "gemini-4-neon", "prompt_tokens": 1200,
                                   "output_tokens": 80, "credits": 4.5}]
    assert result["subagents"] == [{"request_index": 0, "agent_name": "a0", "host_model": "copilot/gemini-4-hydrogen",
                                    "host_model_name": "Gemini 4 Hydrogen", "matches_expected": True,
                                    "model_verified": False}]
    assert result["subagent_model_evidence"] == "host_record"
    # A matching host record is not a verified model: only the server reports one.
    assert result["host_record_match"] is True
    assert result["verified"] is False and result["reason"] == "subagent_model_host_record_only"
    assert "secret" not in json.dumps(result)


def test_chat_session_mismatch_auto_and_missing_server_model_are_not_verified(tmp_path):
    mismatch = dispatch.read_vscode_chat_session(
        _chat(tmp_path, [("copilot/gemini-4-neon", "Gemini 4 Neon")]), expected_profile="gemini-4-hydrogen")
    assert mismatch["subagents"][0]["matches_expected"] is False
    assert mismatch["host_record_match"] is False
    assert mismatch["verified"] is False and mismatch["reason"] == "subagent_model_mismatch"

    auto = dispatch.read_vscode_chat_session(
        _chat(tmp_path, [("copilot/auto", "Auto")]), expected_profile="gemini-4-hydrogen")
    assert auto["subagents"][0]["matches_expected"] is None
    assert auto["host_record_match"] is None
    assert auto["verified"] is False and auto["reason"] == "subagent_model_unknown"

    missing = dispatch.read_vscode_chat_session(_chat(tmp_path, [], resolved=None))
    assert missing["requests"][0]["resolved_model"] is None
    assert missing["verified"] is False and missing["reason"] == "request_model_unresolved"

    blank = dispatch.read_vscode_chat_session(_chat(tmp_path, [], resolved=""))
    assert blank["verified"] is False and blank["reason"] == "request_model_unresolved"


def test_chat_session_without_expectation_reports_host_models_only(tmp_path):
    result = dispatch.read_vscode_chat_session(_chat(tmp_path, [(None, None)]))

    assert result["subagents"][0]["host_model"] is None
    assert result["subagents"][0]["matches_expected"] is None
    assert result["host_record_match"] is None
    assert result["verified"] is False and result["reason"] == "subagent_model_host_record_only"


def test_only_a_session_of_server_resolved_main_requests_is_verified(tmp_path):
    main_only = dispatch.read_vscode_chat_session(_chat(tmp_path, []))
    assert main_only["verified"] is True and main_only["reason"] is None

    nothing_to_match = dispatch.read_vscode_chat_session(_chat(tmp_path, []), expected_profile="gemini-4-hydrogen")
    assert nothing_to_match["verified"] is False and nothing_to_match["reason"] == "no_subagents"

    empty = _write_chat(tmp_path / "empty.jsonl", [{"kind": 0, "v": {"sessionId": "e", "requests": []}}])
    result = dispatch.read_vscode_chat_session(empty)
    assert result["requests"] == [] and result["verified"] is False and result["reason"] == "no_requests"


def test_cli_chat_session_mode_prints_the_report_and_needs_no_session_id(tmp_path, capsys):
    path = _chat(tmp_path, [("copilot/gemini-4-neon", "Gemini 4 Neon")])

    code = cli.main(["--chat-session", str(path), "--expected-profile", "gemini-4-hydrogen"])

    assert code == 1
    assert json.loads(capsys.readouterr().out)["reason"] == "subagent_model_mismatch"
