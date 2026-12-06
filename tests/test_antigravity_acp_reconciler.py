import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from runtime_hooks.adapters.antigravity.acp_exit_reconciler import reconcile


REPO = Path(__file__).resolve().parents[1]
MODULE = "runtime_hooks.adapters.antigravity.acp_exit_reconciler"
SESSION = "native-session"
CALL = "native-call"


def _notification(*, session=SESSION, call=CALL, status="completed", raw_output=None, **metadata):
    update = {"sessionUpdate": "tool_call_update", "toolCallId": call, "status": status}
    if raw_output is not None:
        update["rawOutput"] = raw_output
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": update},
            **metadata}


@pytest.fixture
def observation(tmp_path):
    return {"platform": "antigravity", "event": "post_tool_use", "tool_name": "run_command",
            "session_id": SESSION, "tool_call_id": CALL, "worktree": str(tmp_path),
            "has_error": False, "exit_code": None, "exit_code_available": False}


@pytest.mark.parametrize("outer,inner,expected", [(0, None, "success"), (1, None, "failed"),
                                                   (1, 7, "failed"), (0, 7, "failed")])
def test_native_acp_completion_preserves_outer_and_inner_codes(observation, outer, inner, expected):
    raw_output = {"exit_code": outer, "output": "Inner command exited with code 7"}
    if inner is not None:
        raw_output["command_exit_code"] = inner
    initial = _notification(status="in_progress")
    initial["params"]["update"]["sessionUpdate"] = "tool_call"
    events = [initial, _notification(status="pending"), _notification(status="in_progress"),
              _notification(raw_output=raw_output)]
    result, = reconcile([observation], events, session_worktrees={SESSION: observation["worktree"]})

    assert result["outcome"] == expected
    assert result["acp_exit_code"] == outer
    assert result["command_exit_code"] == inner
    assert result["outcome_scope"] == ("outer_and_inner_command" if inner is not None else "outer_acp_tool")


@pytest.mark.parametrize("kind", ["tool_call", "tool_call_update"])
@pytest.mark.parametrize("position", [0, 1])
def test_any_matching_event_with_other_worktree_is_conflicting(tmp_path, observation, kind, position):
    other = tmp_path / "other"
    other.mkdir()
    conflict = _notification(status="in_progress", cwd=str(other))
    conflict["params"]["update"]["sessionUpdate"] = kind
    completion = _notification(raw_output={"exit_code": 0}, cwd=str(tmp_path))
    events = [completion]
    events.insert(position, conflict)
    result, = reconcile([observation], events)
    assert (result["outcome"], result["reason"]) == ("unknown", "worktree_mismatch")


@pytest.mark.parametrize("terminal", ["completed", "failed", "canceled"])
def test_progress_after_terminal_is_conflicting(observation, terminal):
    events = [_notification(status=terminal, raw_output={"exit_code": 0}, cwd=observation["worktree"]),
              _notification(status="in_progress", cwd=observation["worktree"])]
    result, = reconcile([observation], events)
    assert (result["outcome"], result["reason"]) == ("unknown", "progress_after_completion")


@pytest.mark.parametrize("mutation,reason", [
    ("missing-update", "missing_acp_completion"),
    ("progress-only", "missing_acp_completion"),
    ("wrong-session", "missing_acp_completion"),
    ("wrong-call", "missing_acp_completion"),
    ("missing-acp-call", "missing_acp_completion"),
    ("missing-hook-call", "missing_or_ambiguous_observation_identity"),
    ("conflicting-hook-session", "missing_or_ambiguous_observation_identity"),
    ("wrong-worktree", "worktree_mismatch"),
    ("missing-worktree", "missing_acp_worktree"),
    ("relative-worktree", "invalid_or_conflicting_worktree"),
    ("missing-hook-worktree", "missing_observation_worktree"),
    ("conflicting-metadata", "invalid_or_conflicting_worktree"),
    ("duplicate-completion", "duplicate_acp_completion"),
    ("conflicting-completions", "duplicate_acp_completion"),
    ("duplicate-observation", "duplicate_observation"),
    ("conflicting-hook-code", "conflicting_hook_and_acp_exit_codes"),
    ("conflicting-inner-codes", "conflicting_command_exit_codes"),
])
def test_unbound_or_ambiguous_records_stay_unknown(tmp_path, observation, mutation, reason):
    worktree = observation["worktree"]
    other_tree = tmp_path / "other-worktree"
    other_tree.mkdir()
    event = _notification(raw_output={"exit_code": 0}, cwd=worktree)
    events, rows = [event], [observation]
    payload = event["params"]
    update = payload["update"]
    raw = update["rawOutput"]
    bindings = {}
    if mutation == "missing-update":
        events.clear()
    elif mutation == "progress-only":
        events[:] = [_notification(status="in_progress")]
    elif mutation == "wrong-session":
        payload["sessionId"] = "other-session"
    elif mutation == "wrong-call":
        update["toolCallId"] = "other-call"
    elif mutation == "missing-acp-call":
        del update["toolCallId"]
    elif mutation == "missing-hook-call":
        del observation["tool_call_id"]
    elif mutation == "conflicting-hook-session":
        observation["conversationId"] = "other-session"
    elif mutation == "wrong-worktree":
        event["cwd"] = str(other_tree)
    elif mutation == "missing-worktree":
        del event["cwd"]
        update["rawInput"] = {"cwd": worktree, "CommandLine": "exit 0"}
    elif mutation == "relative-worktree":
        event["cwd"] = "."
    elif mutation == "missing-hook-worktree":
        del observation["worktree"]
    elif mutation == "conflicting-metadata":
        bindings[SESSION] = other_tree
    elif mutation == "duplicate-completion":
        events.append(copy.deepcopy(event))
    elif mutation == "conflicting-completions":
        events.append(_notification(raw_output={"exit_code": 1}, cwd=worktree))
    elif mutation == "duplicate-observation":
        rows.append(observation.copy())
    elif mutation == "conflicting-hook-code":
        observation.update(exit_code=1, exit_code_available=True)
    elif mutation == "conflicting-inner-codes":
        raw.update(command_exit_code=7, inner_exit_code=8)

    assert {(result["outcome"], result["reason"]) for result in reconcile(rows, events, session_worktrees=bindings)} == {
        ("unknown", reason),
    }


def test_canonical_worktree_and_conversation_id_match(tmp_path, observation):
    (tmp_path / "child").mkdir()
    observation["conversationId"] = observation.pop("session_id")
    event = _notification(raw_output={"exit_code": 0})
    event["params"]["cwd"] = str(tmp_path / "child" / "..")
    result, = reconcile([observation], [event])
    assert result["outcome"] == "success"
    assert result["worktree"] == str(tmp_path.resolve())


@pytest.mark.parametrize("raw_output,reason", [
    (None, "missing_acp_exit_code"),
    ({"output": "Command exited with code 0", "hook_exit_code": 0}, "missing_acp_exit_code"),
    ({"exit_code": True}, "invalid_exit_code"),
    ({"exit_code": 0.0}, "invalid_exit_code"),
    ({"exit_code": "0"}, "invalid_exit_code"),
])
def test_numeric_exit_is_required_on_acp_completion(observation, raw_output, reason):
    event = _notification(raw_output=raw_output, cwd=observation["worktree"])
    result, = reconcile([observation], [event])
    assert (result["outcome"], result["reason"]) == ("unknown", reason)


@pytest.mark.parametrize("status,raw_output,hook_flags,expected", [
    ("cancelled", None, {}, "canceled"),
    ("completed", {"exit_code": 0, "timed_out": True}, {}, "timeout"),
    ("completed", None, {"timeout": True}, "timeout"),
    ("completed", {"exit_code": 0, "error": "error status"}, {}, "unknown"),
    ("completed", {"exit_code": 0}, {"has_error": True}, "unknown"),
    ("failed", {"exit_code": 0}, {}, "unknown"),
    ("failed", None, {}, "unknown"),
    ("completed", {"exit_code": 0, "timedOut": True}, {"canceled": True}, "unknown"),
])
def test_reported_signals_prevent_false_success(observation, status, raw_output, hook_flags, expected):
    event = _notification(status=status, raw_output=raw_output, cwd=observation["worktree"])
    result, = reconcile([observation | hook_flags], [event])
    assert result["outcome"] == expected


def test_acp_without_hook_observation_stays_unknown(tmp_path):
    event = _notification(raw_output={"exit_code": 0}, cwd=str(tmp_path))
    result, = reconcile([], [event])
    assert (result["outcome"], result["reason"]) == ("unknown", "missing_observation")


def test_structured_hook_exit_without_acp_stays_unknown(observation):
    result, = reconcile([observation | {"exit_code": 0, "exit_code_available": True}], [])
    assert (result["outcome"], result["reason"]) == ("unknown", "missing_acp_completion")


def test_progress_update_cannot_supply_an_exit_code(observation):
    progress = _notification(status="in_progress", raw_output={"exit_code": 1}, cwd=observation["worktree"])
    completion = _notification(raw_output={"exit_code": 0}, cwd=observation["worktree"])
    result, = reconcile([observation], [progress, completion])
    assert (result["outcome"], result["reason"]) == ("unknown", "invalid_acp_update")


def test_interleaved_acp_calls_are_matched_independently(observation):
    observations = [observation, observation | {"session_id": "second-session"},
                    observation | {"tool_call_id": "second-call"}]
    events = [
        _notification(call="second-call", raw_output={"exit_code": 1}),
        _notification(session="second-session", raw_output={"exit_code": 0}),
        _notification(raw_output={"exit_code": 1}),
    ]
    worktrees = {session: observation["worktree"] for session in (SESSION, "second-session")}
    assert [result["outcome"] for result in reconcile(observations, events, session_worktrees=worktrees)] == [
        "failed", "success", "failed",
    ]


def _run_cli(directory, capture, *options):
    return subprocess.run([sys.executable, "-B", "-m", MODULE, "--observations", str(directory),
                           "--acp-events", str(capture), "--json", *options], cwd=REPO,
                          capture_output=True, text=True, check=False)


@pytest.mark.parametrize(("fields", "outcome", "reason", "inner"), [
    ({"command_exit_code": 7}, "failed", "nonzero_command_exit_code", 7),
    ({"tool_response": {"inner_exit_code": 8}}, "failed", "nonzero_command_exit_code", 8),
    ({"command_exit_code": 0, "inner_exit_code": 7}, "unknown", "conflicting_command_exit_codes", None),
    ({"command_exit_code": 0, "result": {"command_exit_code": 7}}, "unknown", "invalid_exit_code", None),
    ({"inner_exit_code": {"private": "invalid payload"}}, "unknown", "invalid_exit_code", None),
    ({"inner_exit_code": None}, "unknown", "invalid_exit_code", None),
])
def test_hook_to_acp_keeps_structured_inner_exit_evidence(tmp_path, fields, outcome, reason, inner):
    payload = {"conversationId": SESSION, "cwd": str(tmp_path),
               "toolCall": {"name": "run_command", "id": CALL}, **fields}
    subprocess.run([sys.executable, "-B", "-m", "runtime_hooks.adapters.shared_tool_hook",
                    "--platform", "antigravity", "--event", "post_tool_use"], cwd=REPO,
                   input=json.dumps(payload), text=True, capture_output=True, check=True)
    observed = tmp_path / "artifacts/runtime/hook-observations" / SESSION / "tool-events.jsonl"
    contents = observed.read_text(encoding="utf-8")
    assert "invalid payload" not in contents
    event = _notification(raw_output={"exit_code": 0}, cwd=str(tmp_path))
    result, = reconcile([json.loads(contents)], [event])
    assert (result["outcome"], result["reason"], result["command_exit_code"]) == (outcome, reason, inner)


@pytest.mark.parametrize("file_format", ["jsonl", "json"])
def test_cli_reconciles_real_hook_record_with_native_shape(tmp_path, file_format):
    payload = {"conversationId": SESSION, "cwd": str(tmp_path),
               "toolCall": {"name": "run_command", "id": CALL, "args": {"CommandLine": "exit 7"}}}
    hook = subprocess.run([sys.executable, "-B", "-m", "runtime_hooks.adapters.shared_tool_hook",
                           "--platform", "antigravity", "--event", "post_tool_use"], cwd=REPO,
                          input=json.dumps(payload), text=True, capture_output=True, check=True)
    assert json.loads(hook.stdout) == {}
    runtime = tmp_path / "artifacts/runtime"
    observations = runtime / "hook-observations" / SESSION
    sessions = runtime / "sessions" / SESSION
    sessions.mkdir(parents=True)
    envelope = sessions / "session-envelope.json"
    envelope.write_text('{"exit_code": 0}', encoding="utf-8")
    capture = tmp_path / f"capture.{file_format}"

    missing = _run_cli(observations, capture)
    assert missing.returncode == 0
    result, = json.loads(missing.stdout)
    assert result["outcome"] == "unknown"
    assert result["acp_exit_code"] is None

    event = _notification(raw_output={"exit_code": 1, "output": "Private ACP output"})
    content = json.dumps([event], indent=2) if file_format == "json" else json.dumps(event) + "\n"
    capture.write_text(content, encoding="utf-8")
    completed = _run_cli(observations, capture, "--session-worktree", f"{SESSION}={tmp_path}")
    assert completed.returncode == 0, completed.stderr
    result, = json.loads(completed.stdout)
    assert result["session_id"] == SESSION and result["tool_call_id"] == CALL
    assert (result["outcome"], result["acp_exit_code"], result["command_exit_code"]) == ("failed", 1, None)
    assert "Private ACP output" not in completed.stdout
    assert envelope.read_text(encoding="utf-8") == '{"exit_code": 0}'


@pytest.mark.parametrize("file_format", ["jsonl", "json"])
def test_cli_reports_duplicate_exit_fields_per_record(tmp_path, observation, file_format):
    rows = tmp_path / "observations.jsonl"
    rows.write_text(json.dumps(observation), encoding="utf-8")
    event = _notification(raw_output={"exit_code": 0}, cwd=str(tmp_path))
    capture = tmp_path / "capture.jsonl"
    content = json.dumps([event]) if file_format == "json" else json.dumps(event)
    capture.write_text(content.replace('"exit_code": 0', '"exit_code": 1, "exit_code": 0'), encoding="utf-8")
    completed = _run_cli(rows, capture)
    assert completed.returncode == 0, completed.stderr
    result, = json.loads(completed.stdout)
    assert (result["outcome"], result["reason"]) == ("unknown", "duplicate_acp_exit_code")


def test_conflicting_hook_exit_codes_prevent_acp_success(observation):
    event = _notification(raw_output={"exit_code": 0}, cwd=observation["worktree"])
    result, = reconcile([observation | {"exit_code_conflict": True, "has_error": False}], [event])
    assert (result["outcome"], result["reason"]) == ("unknown", "hook_exit_code_conflict")
