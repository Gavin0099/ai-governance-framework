import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "runtime_hooks/adapters/shared_tool_hook.py"
REASON = "Destructive shell command blocked by the opt-in guard."


def run(platform, event, payload, guard=False, env_extra=None):
    env = os.environ.copy()
    env.pop("AI_GOVERNANCE_ENABLE_DESTRUCTIVE_GUARD", None)
    env.update(env_extra or {})
    command = [sys.executable, str(SCRIPT), "--platform", platform, "--event", event]
    if guard:
        command.append("--enable-destructive-guard")
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    result = subprocess.run(command, input=raw, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.decode("utf-8"))


@pytest.mark.parametrize("platform,payload,expected", [
    ("claude", {"tool_name": "Bash", "tool_input": {"command": "git push --force"}}, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REASON}}),
    ("copilot", {"toolName": "powershell", "toolArgs": '{"command":"git push -f"}'}, {"permissionDecision": "deny", "permissionDecisionReason": REASON}),
    ("vscode", {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}}, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REASON}}),
    ("antigravity", {"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}}, {"decision": "deny", "reason": REASON}),
])
def test_deny_contract(platform, payload, expected):
    assert run(platform, "pre_tool_use", payload, guard=True) == expected


@pytest.mark.parametrize("platform", ["claude", "copilot", "vscode", "antigravity"])
def test_guard_off(platform):
    assert run(platform, "pre_tool_use", {"tool_name": "Bash", "tool_input": {"command": "git push --force"}}) == ({"decision": "allow"} if platform == "antigravity" else {})


@pytest.mark.parametrize("name", ["exec_command", "shell_command", "shell", "local_shell", "bash", "powershell", "terminal"])
def test_codex_guard(name):
    payload = {"tool_name": name, "tool_input": {"command": "git reset --hard"}}
    assert run("codex", "pre_tool_use", payload) == {}
    assert run("codex", "pre_tool_use", payload, guard=True) == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REASON}}


def test_vscode_run_in_terminal_guard_on_and_off():
    payload = {"tool_name": "run_in_terminal", "tool_input": {"command": "git reset --hard"}}
    assert run("vscode", "pre_tool_use", payload, guard=True) == {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REASON}}
    assert run("vscode", "pre_tool_use", payload) == {}


@pytest.mark.parametrize("name,command", [("Task", "rm -rf /"), ("Agent", "rm -rf /"), ("Read", "rm -rf /"), ("view", "rm -rf /"), ("edit", "rm -rf /"), ("bash", "pytest -q"), ("bash", "git status")])
def test_safe_tools(name, command):
    assert run("claude", "pre_tool_use", {"tool_name": name, "tool_input": {"command": command}}, True) == {}


@pytest.mark.parametrize("command", ["git push --force-with-lease", "rm -rf /tmp/foo"])
def test_guard_allows_safe_commands(command):
    assert run("claude", "pre_tool_use", {"tool_name": "Bash", "tool_input": {"command": command}}, guard=True) == {}


@pytest.mark.parametrize("command", ["rm -rf ~", "Remove-Item C:\\ -Recurse -Force", "Remove-Item -Force -Recurse 'C:\\'"])
def test_destructive_patterns(command):
    result = run("copilot", "pre_tool_use", {"toolName": "powershell", "toolArgs": {"command": command}}, env_extra={"AI_GOVERNANCE_ENABLE_DESTRUCTIVE_GUARD": "1"})
    assert result == {"permissionDecision": "deny", "permissionDecisionReason": REASON}


def test_post_writes_bounded_event(tmp_path):
    payload = {"conversationId": "abc_123", "cwd": str(tmp_path), "toolCall": {"name": "測試"}, "tool_error": "錯" * 300}
    assert run("antigravity", "post_tool_use", payload) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/abc_123/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["platform"] == "antigravity" and event["tool_name"] == "測試"
    assert event["has_error"] is True and event["error_preview"] == "錯" * 240
    assert event["timestamp"] and event["handler_elapsed_ms"] >= 0


@pytest.mark.parametrize("platform", ["vscode", "codex"])
def test_post_preserves_session_ownership(tmp_path, platform):
    session = tmp_path / "artifacts/runtime/sessions/safe"
    session.mkdir(parents=True)
    envelope = session / "session-envelope.json"
    envelope.write_text('{"existing": true}', encoding="utf-8")
    assert run(platform, "post_tool_use", {"cwd": str(tmp_path), "session_id": "safe"}) == {}
    assert {p.name for p in session.iterdir()} == {"session-envelope.json"}
    assert envelope.read_text(encoding="utf-8") == '{"existing": true}'
    assert (tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").is_file()
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["platform"] == platform


@pytest.mark.parametrize("name,args,expected", [
    ("invoke_subagent", {"Role": "reviewer", "TypeName": "audit", "Model": "example"}, ("reviewer", "audit", "example", None)),
    ("SEND_MESSAGE", {"Recipient": "agent-1"}, (None, None, None, "agent-1")),
])
def test_antigravity_subagent_observation(tmp_path, name, args, expected):
    payload = {"cwd": str(tmp_path), "session_id": "safe", "toolCall": {"name": name, "args": args}, "error": "failure"}
    assert run("antigravity", "post_tool_use", payload) == {}
    directory = tmp_path / "artifacts/runtime/hook-observations/safe"
    assert json.loads((directory / "tool-events.jsonl").read_text(encoding="utf-8"))["tool_name"] == name
    event = json.loads((directory / "subagent-events.jsonl").read_text(encoding="utf-8"))
    assert (event["role"], event["type_name"], event["model"], event["recipient"]) == expected
    assert event["platform"] == "antigravity" and event["event"] == "subagent_tool_observed"
    assert event["source"] == "post_tool_use_alternative" and event["session_id"] == "safe"
    assert event["tool_name"] == name and event["has_error"] is True
    assert event["timestamp"] and isinstance(event["handler_elapsed_ms"], float)
    assert not (tmp_path / "artifacts/runtime/sessions").exists()


def test_antigravity_regular_tool_has_no_subagent_observation(tmp_path):
    payload = {"cwd": str(tmp_path), "session_id": "safe", "toolCall": {"name": "run_command", "args": {}}}
    assert run("antigravity", "post_tool_use", payload) == {}
    directory = tmp_path / "artifacts/runtime/hook-observations/safe"
    assert (directory / "tool-events.jsonl").is_file()
    assert not (directory / "subagent-events.jsonl").exists()


def test_traversal_rejected(tmp_path):
    assert run("claude", "post_tool_use", {"cwd": str(tmp_path), "session_id": "../evil"}) == {}
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
@pytest.mark.parametrize("link_at", ["observations", "session"])
def test_junction_escape_rejected(tmp_path, link_at):
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    outside.mkdir()
    observations = root / "artifacts/runtime/hook-observations"
    link = observations if link_at == "observations" else observations / "safe"
    link.parent.mkdir(parents=True)
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    assert result.returncode == 0, result.stderr
    assert run("claude", "post_tool_use", {"cwd": str(root), "session_id": "safe"}) == {}
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_observations_junction_to_sessions_rejected(tmp_path):
    runtime = tmp_path / "artifacts/runtime"
    sessions = runtime / "sessions"
    sessions.mkdir(parents=True)
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(runtime / "hook-observations"), str(sessions)], capture_output=True)
    assert result.returncode == 0, result.stderr
    payload = {"cwd": str(tmp_path), "session_id": "safe", "toolCall": {"name": "invoke_subagent"}}
    assert run("antigravity", "post_tool_use", payload) == {}
    assert list(sessions.iterdir()) == []


def test_subagent_target_symlink_escape_rejected(tmp_path):
    directory = tmp_path / "artifacts/runtime/hook-observations/safe"
    directory.mkdir(parents=True)
    outside = tmp_path / "outside.jsonl"
    outside.write_text("unchanged", encoding="utf-8")
    try:
        (directory / "subagent-events.jsonl").symlink_to(outside)
    except OSError:
        pytest.skip("file symlinks unavailable")
    payload = {"cwd": str(tmp_path), "session_id": "safe", "toolCall": {"name": "invoke_subagent"}}
    assert run("antigravity", "post_tool_use", payload) == {}
    assert (directory / "tool-events.jsonl").is_file()
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("payload", [b"{", b"\xff", b"[]", b"null"])
@pytest.mark.parametrize("event", ["pre_tool_use", "post_tool_use"])
def test_invalid_input_and_cp1252(payload, event):
    assert run("antigravity", event, payload, True, {"PYTHONIOENCODING": "cp1252"}) == ({"decision": "allow"} if event == "pre_tool_use" else {})
