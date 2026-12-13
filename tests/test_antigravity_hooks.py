"""Subprocess contracts for the optional Antigravity hooks."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools.shared_closeout_ownership import _initial

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "runtime_hooks" / "adapters" / "antigravity"
ERROR_HOOK = HOOKS.parent / "shared_error_hook.py"


def invoke(hook, data, *, cp1252=False, args=(), extra_env=None):
    env = os.environ.copy()
    env.pop("AI_GOVERNANCE_MAX_INVOCATIONS", None)
    if extra_env:
        env.update(extra_env)
    if cp1252:
        env["PYTHONIOENCODING"] = "cp1252"
    return subprocess.run([sys.executable, str(HOOKS / hook), *args], input=data,
                          capture_output=True, env=env, check=False)


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def invoke_error(data, *, platform="codex", event="interrupt"):
    return invoke(ERROR_HOOK, data, cp1252=True, args=("--platform", platform, "--event", event))


@pytest.mark.parametrize(("prompt", "tier", "profile"), [
    ("summarize this document", "T1", "gemini-4-hydrogen-low"),
    ("fix the failing unit test bug in parser", "T2", "gemini-4-hydrogen-medium"),
    ("security review of the boundary validator", "T3", "gemini-4-hydrogen-xhigh"),
])
def test_pre_invocation_routes_prompt(prompt, tier, profile):
    result = invoke("pre_invocation.py", encoded({"lastUserInput": prompt, "invocationNum": 0}))
    assert result.returncode == 0
    output = json.loads(result.stdout)
    assert list(output) == ["injectSteps"] and len(output["injectSteps"]) == 1
    hint = output["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert tier in hint and profile in hint
    assert "Agent tool" not in hint and "hand the work to a subagent" not in hint
    assert "main session" in hint


def test_pre_invocation_t0_guidance():
    result = invoke("pre_invocation.py", encoded({"lastUserInput": "Run the tests"}))
    hint = json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
    assert result.returncode == 0 and "T0" in hint and "deterministic" in hint


@pytest.mark.parametrize("payload", [{"lastUserInput": "ok"},
                                    {"lastUserInput": "fix the parser", "invocationNum": 2},
                                    {"lastUserInput": "fix the parser", "invocationNum": 1},
                                    {"lastUserInput": "fix the parser", "invocationNumber": 2},
                                    {"lastUserInput": "fix the parser", "invocationNum": 2, "invocationNumber": 1}])
def test_pre_invocation_no_hint(payload):
    result = invoke("pre_invocation.py", encoded(payload))
    assert result.returncode == 0 and json.loads(result.stdout) == {}


def test_pre_invocation_bad_json_fails_open():
    assert invoke("pre_invocation.py", b"{").returncode == 0


@pytest.mark.parametrize("counter", [{"invocationNumber": 0},
                                    {"invocationNum": 0, "invocationNumber": 2}])
def test_pre_invocation_counter_fallback_and_precedence(counter):
    result = invoke("pre_invocation.py", encoded({"lastUserInput": "fix the parser", **counter}))
    assert result.returncode == 0
    assert "T2" in json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]


def test_pre_invocation_cp1252_stdout():
    result = invoke("pre_invocation.py", encoded({"lastUserInput": "summarize this document 中文"}), cp1252=True)
    assert result.returncode == 0 and "T1" in json.loads(result.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]


def test_stop_records_observation(tmp_path):
    payload = {"conversationId": "conv-123", "cwd": str(tmp_path),
               "continuationActive": True, "error": None}
    result = invoke("stop.py", encoded(payload))
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/antigravity-stop.json"
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    observation = json.loads(path.read_text(encoding="utf-8"))
    assert observation.pop("handler_elapsed_ms") >= 0
    assert observation == {**payload, "terminationReason": None, "fullyIdle": None,
                           "executionNum": None, "handover_state": "incomplete", "formal_closeout": False}
    assert observation["formal_closeout"] is False


@pytest.mark.parametrize(("reason", "idle", "error", "state"), [
    ("NO_TOOL_CALL", True, None, "ready"),
    ("", None, "", "incomplete"),
    (None, True, None, "incomplete"),
    ("NO_TOOL_CALL", None, None, "incomplete"),
    ("NO_TOOL_CALL", "true", None, "incomplete"),
    ("USER_CANCELED", False, {"message": "Canceled"}, "interrupted"),
    ("MAX_INVOCATIONS", True, None, "interrupted"),
    ("MAX_FORCED_INVOCATIONS", None, None, "interrupted"),
    ("MAX_TOKEN_BUDGET_EXCEEDED", None, None, "interrupted"),
    ("TERMINAL_CUSTOM_HOOK", None, None, "interrupted"),
    ("ERROR", None, None, "error"),
    ("NO_TOOL_CALL", True, "Request failed", "error"),
    ("NO_TOOL_CALL", False, None, "incomplete"),
    ("UNKNOWN_REASON", True, None, "incomplete"),
])
def test_stop_classifies_handover(tmp_path, reason, idle, error, state):
    payload = {"conversationId": "conv-123", "cwd": str(tmp_path), "error": error,
               "terminationReason": reason, "fullyIdle": idle, "executionNum": 7}
    result = invoke("stop.py", encoded(payload))
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/antigravity-stop.json"
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    observation = json.loads(path.read_text(encoding="utf-8"))
    assert observation["terminationReason"] == reason
    assert observation["fullyIdle"] is (idle if isinstance(idle, bool) else None)
    assert observation["error"] == error
    assert observation["executionNum"] == 7
    assert observation["handover_state"] == state
    assert observation["formal_closeout"] is False


def test_stop_normalizes_invalid_idle_and_execution_types(tmp_path):
    result = invoke("stop.py", encoded({"conversationId": "conv-123", "cwd": str(tmp_path),
                                        "fullyIdle": 0, "executionNum": True}))
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/antigravity-stop.json"
    observation = json.loads(path.read_text(encoding="utf-8"))
    assert observation["fullyIdle"] is None
    assert observation["executionNum"] is None
    assert observation["handover_state"] == "incomplete"


def test_stop_completed_continuation_can_be_ready(tmp_path):
    # continuationActive means a prior Stop initiated this turn, not that
    # background work is still running (fullyIdle carries that signal).
    payload = {"conversationId": "conv-123", "cwd": str(tmp_path),
               "continuationActive": True, "terminationReason": "NO_TOOL_CALL",
               "fullyIdle": True, "error": None}
    invoke("stop.py", encoded(payload))
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/antigravity-stop.json"
    observation = json.loads(path.read_text(encoding="utf-8"))
    assert observation["handover_state"] == "ready"
    assert observation["formal_closeout"] is False


def test_stop_preserves_exclusive_session_identity_directory(tmp_path):
    sid = "conv-123"
    session_dir = tmp_path / "artifacts/runtime/sessions" / sid
    session_dir.mkdir(parents=True)
    envelope = session_dir / "session-envelope.json"
    envelope.write_text("{}\n", encoding="utf-8")
    (tmp_path / "artifacts/runtime/shared-closeout").mkdir(parents=True)

    result = invoke("stop.py", encoded({"conversationId": sid, "cwd": str(tmp_path)}))

    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    assert (tmp_path / "artifacts/runtime/hook-observations" / sid / "antigravity-stop.json").is_file()
    assert list(session_dir.iterdir()) == [envelope]
    _initial(tmp_path.resolve(), sid)


def test_stop_rejects_traversal(tmp_path):
    result = invoke("stop.py", encoded({"conversationId": "../evil", "cwd": str(tmp_path)}))
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    assert list(tmp_path.iterdir()) == []


def test_stop_rejects_session_symlink_outside_observations(tmp_path):
    observations = tmp_path / "artifacts/runtime/hook-observations"
    observations.mkdir(parents=True)
    outside = tmp_path / "other"
    outside.mkdir()
    try:
        (observations / "conv-123").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"Directory symlink unavailable: {exc}")
        junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(observations / "conv-123"), str(outside)],
                                  capture_output=True, check=False)
        if junction.returncode:
            pytest.skip(f"Directory symlink and junction unavailable: {exc}")
    result = invoke("stop.py", encoded({"conversationId": "conv-123", "cwd": str(tmp_path)}))
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}
    assert not (outside / "antigravity-stop.json").exists()


def test_stop_bad_json_fails_open():
    result = invoke("stop.py", b"{")
    assert result.returncode == 0 and json.loads(result.stdout) == {"decision": "stop"}


def post_payload(root, number=2):
    return {"conversationId": "conv-123", "workspacePaths": [str(root)], "cwd": str(root),
            "transcriptPath": "", "modelName": "模型", "invocationNum": number,
            "initialNumSteps": 4}


def test_post_invocation_records_and_preserves_sessions(tmp_path):
    session = tmp_path / "artifacts/runtime/sessions/conv-123/session-envelope.json"
    session.parent.mkdir(parents=True)
    session.write_text("existing", encoding="utf-8")
    result = invoke("post_invocation.py", encoded(post_payload(tmp_path)), cp1252=True)
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/invocation-events.jsonl"
    assert result.returncode == 0
    assert json.loads(result.stdout) == {"injectSteps": [], "terminationBehavior": ""}
    observation = json.loads(path.read_text(encoding="utf-8"))
    assert observation["timestamp"]
    assert {k: observation[k] for k in ("platform", "event", "conversation_id", "invocation_num",
            "initial_num_steps", "model_name", "max_invocations_triggered")} == {
                "platform": "antigravity", "event": "post_invocation", "conversation_id": "conv-123",
                "invocation_num": 2, "initial_num_steps": 4, "model_name": "模型",
                "max_invocations_triggered": False}
    assert isinstance(observation["handler_elapsed_ms"], float)
    assert session.read_text(encoding="utf-8") == "existing"
    assert list(session.parent.iterdir()) == [session]


def test_post_invocation_guard_boundary_and_append(tmp_path):
    for number in (2, 3):
        result = invoke("post_invocation.py", encoded(post_payload(tmp_path, number)),
                        args=("--max-invocations", "3"))
        assert result.returncode == 0
        output = json.loads(result.stdout)
        if number == 2:
            assert output == {"injectSteps": [], "terminationBehavior": ""}
        else:
            assert output == {"injectSteps": [{"errorMessage": {"userMessage":
                "Governance PostInvocation guard: invocationNum 3 reached max-invocations limit (3)."}}],
                "terminationBehavior": "terminate"}
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/invocation-events.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["max_invocations_triggered"] for record in records] == [False, True]


@pytest.mark.parametrize(("value", "termination"), [("3", "terminate"), ("0", ""), ("-1", "")])
def test_post_invocation_environment_guard(tmp_path, value, termination):
    result = invoke("post_invocation.py", encoded(post_payload(tmp_path, 3)),
                    extra_env={"AI_GOVERNANCE_MAX_INVOCATIONS": value})
    assert result.returncode == 0 and json.loads(result.stdout)["terminationBehavior"] == termination


@pytest.mark.parametrize("script", ["post_invocation.py", ERROR_HOOK])
def test_hook_rejects_observation_root_escape(tmp_path, script):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    runtime = tmp_path / "artifacts/runtime"
    runtime.mkdir(parents=True)
    link = runtime / "hook-observations"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if os.name != "nt":
            pytest.skip(f"Directory symlink unavailable: {exc}")
        junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                  capture_output=True, check=False)
        if junction.returncode:
            pytest.skip(f"Directory symlink and junction unavailable: {exc}")
    if script == ERROR_HOOK:
        result = invoke_error(encoded({"session_id": "conv-123", "cwd": str(tmp_path)}))
    else:
        result = invoke(script, encoded(post_payload(tmp_path)))
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
@pytest.mark.parametrize("script", ["stop.py", "post_invocation.py", ERROR_HOOK])
def test_observation_root_junction_to_sessions_is_rejected(tmp_path, script):
    runtime = tmp_path / "artifacts/runtime"
    sessions = runtime / "sessions"
    sessions.mkdir(parents=True)
    marker = sessions / "existing.txt"
    marker.write_text("preserve", encoding="utf-8")
    junction = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(runtime / "hook-observations"), str(sessions)],
        capture_output=True, check=False,
    )
    assert junction.returncode == 0, junction.stderr
    payload = post_payload(tmp_path) if script == "post_invocation.py" else {
        "conversationId": "conv-123", "cwd": str(tmp_path)
    }
    result = invoke_error(encoded(payload)) if script == ERROR_HOOK else invoke(script, encoded(payload))
    assert result.returncode == 0
    assert json.loads(result.stdout) == ({"decision": "stop"} if script == "stop.py" else {})
    assert list(sessions.iterdir()) == [marker]
    assert marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.parametrize("data", [b"{", b"[]", b'\xff'])
def test_post_invocation_bad_input_fails_open(data):
    result = invoke("post_invocation.py", data)
    assert result.returncode == 0 and json.loads(result.stdout) == {}


def test_post_invocation_write_failure_fails_open(tmp_path):
    (tmp_path / "artifacts").write_text("not a directory", encoding="utf-8")
    result = invoke("post_invocation.py", encoded(post_payload(tmp_path, 3)),
                    args=("--max-invocations", "3"))
    assert result.returncode == 0 and json.loads(result.stdout) == {}


@pytest.mark.parametrize(("platform", "event", "sid_key", "root_key", "type_key", "preview_key"), [
    ("codex", "interrupt", "session_id", "cwd", "reason", "details"),
    ("claude", "stop_failure", "session_id", "cwd", "error_type", "error"),
    ("copilot", "error_occurred", "sessionId", "cwd", "errorType", "message"),
    ("vscode", "error_occurred", "sessionId", "project_root", "error_type", "message"),
    ("antigravity", "interrupt", "conversationId", "cwd", "terminationReason", "error"),
])
def test_shared_error_records_observation_without_touching_session(
    tmp_path, platform, event, sid_key, root_key, type_key, preview_key,
):
    sid = "error-123"
    runtime = tmp_path / "artifacts/runtime"
    envelope = runtime / "sessions" / sid / "session-envelope.json"
    envelope.parent.mkdir(parents=True)
    envelope.write_text("existing envelope", encoding="utf-8")
    path = runtime / "hook-observations" / sid / "error-events.jsonl"
    payload = {sid_key: sid, root_key: str(tmp_path), type_key: "timeout", preview_key: "模型逾時"}

    result = invoke_error(encoded(payload), platform=platform, event=event)

    assert result.returncode == 0 and result.stdout == b"{}\n"
    records = path.read_text(encoding="utf-8").splitlines()
    assert len(records) == 1
    record = json.loads(records[0])
    assert datetime.fromisoformat(record.pop("timestamp")).tzinfo == timezone.utc
    assert record.pop("handler_elapsed_ms") >= 0
    assert record["incomplete_session"] is True
    assert record["formal_closeout"] is False
    assert record == {"platform": platform, "event": event, "session_id": sid,
                      "error_type": "timeout", "error_preview": "模型逾時",
                      "incomplete_session": True, "formal_closeout": False}
    assert list(envelope.parent.iterdir()) == [envelope]
    assert envelope.read_text(encoding="utf-8") == "existing envelope"


def test_shared_error_appends_bounded_previews(tmp_path):
    payload = {"conversation_id": "conv-123", "cwd": str(tmp_path)}
    for error in ({"error": "", "message": "測" * 241}, {"details": {"message": "Interrupted"}}):
        result = invoke_error(encoded({**payload, **error}))
        assert result.returncode == 0 and result.stdout == b"{}\n"
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/error-events.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [record["error_preview"] for record in records] == ["測" * 240, '{"message": "Interrupted"}']


@pytest.mark.parametrize(("error", "expected_type"), [
    ("unknown", "unknown"), ("invalid_request", "invalid_request"), ("", None),
    ("Provider error text " * 30, None),
])
def test_claude_stop_failure_preserves_native_error_type(tmp_path, error, expected_type):
    sid = "claude-stop-failure"
    payload = {
        "hook_event_name": "StopFailure",
        "session_id": sid,
        "cwd": str(tmp_path),
        "error": error,
        "last_assistant_message": "API error with provider response details",
    }

    result = invoke_error(encoded(payload), platform="claude", event="stop_failure")

    assert result.returncode == 0 and result.stdout == b"{}\n"
    runtime = tmp_path / "artifacts/runtime"
    path = runtime / "hook-observations" / sid / "error-events.jsonl"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["error_type"] == expected_type
    assert record["error_preview"] == error[:240]
    assert record["incomplete_session"] is True
    assert record["formal_closeout"] is False
    assert not (runtime / "sessions").exists()
    assert not (runtime / "shared-closeout").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_shared_error_rejects_target_inside_resolved_sessions(tmp_path):
    runtime = tmp_path / "artifacts/runtime"
    observations = runtime / "hook-observations"
    session_storage = observations / "identity-registry"
    session_storage.mkdir(parents=True)
    marker = session_storage / "session-envelope.json"
    marker.write_text("preserve", encoding="utf-8")
    for link in (runtime / "sessions", observations / "conv-123"):
        junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(session_storage)],
                                  capture_output=True, check=False)
        assert junction.returncode == 0, junction.stderr

    result = invoke_error(encoded({"session_id": "conv-123", "cwd": str(tmp_path)}))

    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert list(session_storage.iterdir()) == [marker]
    assert marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_shared_error_rechecks_resolved_sessions_after_mkdir(tmp_path, monkeypatch):
    from runtime_hooks.adapters.shared_error_hook import observation_target

    runtime = tmp_path / "artifacts/runtime"
    target_dir = runtime / "hook-observations/conv-123"
    target_dir.parent.mkdir(parents=True)
    original_mkdir = Path.mkdir

    def mkdir_then_link_sessions(path, *args, **kwargs):
        original_mkdir(path, *args, **kwargs)
        if path == target_dir:
            junction = subprocess.run(["cmd", "/c", "mklink", "/J", str(runtime / "sessions"), str(path)],
                                      capture_output=True, check=False)
            assert junction.returncode == 0, junction.stderr

    monkeypatch.setattr(Path, "mkdir", mkdir_then_link_sessions)
    with pytest.raises(ValueError, match="isolation boundary"):
        observation_target(str(tmp_path), "conv-123", "error-events.jsonl")
    assert list(target_dir.iterdir()) == []


@pytest.mark.parametrize("data", [b"", b"{", b"[]", b"\xff"])
def test_shared_error_malformed_stdin_fails_open(data):
    result = invoke_error(data)
    assert result.returncode == 0 and result.stdout == b"{}\n"


def test_shared_error_invalid_event_fails_open():
    result = invoke_error(b"{}", event="session_end")
    assert result.returncode == 0 and result.stdout == b"{}\n"


def test_shared_error_rejects_traversal(tmp_path):
    result = invoke_error(encoded({"session_id": "../sessions", "cwd": str(tmp_path)}))
    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert list(tmp_path.iterdir()) == []


def test_shared_error_write_failure_fails_open(tmp_path):
    path = tmp_path / "artifacts/runtime/hook-observations/conv-123/error-events.jsonl"
    path.mkdir(parents=True)
    result = invoke_error(encoded({"session_id": "conv-123", "cwd": str(tmp_path)}))
    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert list(path.iterdir()) == []
