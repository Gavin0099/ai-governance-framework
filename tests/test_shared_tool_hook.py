import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest
from tests.test_orchestrator_delivery import product, make_plan, route
from governance_tools.orchestrator_packet import materialize_packet
from governance_tools.orchestrator_status import advance

SCRIPT = Path(__file__).resolve().parents[1] / "runtime_hooks/adapters/shared_tool_hook.py"
REASON = "Destructive shell command blocked by the opt-in guard."


def run(platform, event, payload, guard=False, env_extra=None, cwd=None, *, model_select=False):
    env = os.environ.copy()
    env.pop("AI_GOVERNANCE_ENABLE_DESTRUCTIVE_GUARD", None)
    env.update(env_extra or {})
    command = [sys.executable, str(SCRIPT), "--platform", platform, "--event", event]
    if guard:
        command.append("--enable-destructive-guard")
    if model_select:
        command.append("--enable-codex-model-select")
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    result = subprocess.run(command, input=raw, capture_output=True, env=env, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.decode("utf-8"))


@pytest.mark.parametrize(("description", "model", "effort"), [
    ("Independently review the changed receipt reader", "gpt-6.1-terra", "medium"),
    ("Summarize the linked results", "gpt-6-luna", "low"),
])
def test_codex_model_select_rewrites_qualified_native_calls(description, model, effort):
    args = {"task_name": "delegated-check", "message": description,
            "fork_turns": "none", "environment_ids": ["local"]}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}

    assert run("codex", "pre_tool_use", payload) == {}
    assert run("codex", "pre_tool_use", payload, model_select=True) == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": {**args, "model": model, "reasoning_effort": effort},
        },
    }


@pytest.mark.parametrize(("message", "model", "effort"), [
    ("gAAAA_synthetic_ciphertext_for_hook_test_only", None, None),
    ("Summarize the linked results", "gpt-6-luna", "low"),
])
def test_codex_model_select_opaque_message_and_plaintext_control(monkeypatch, message, model, effort):
    # Synthetic ciphertext-shaped input; no real token or Task Packet binding.
    monkeypatch.delenv("AI_GOVERNANCE_CODEX_TASK_PACKET", raising=False)
    monkeypatch.delenv("AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256", raising=False)
    args = {"task_name": "delegated-check", "message": message, "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}
    result = run("codex", "pre_tool_use", payload, model_select=True)

    if model is None:
        assert result == {}
    else:
        assert result == {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": {**args, "model": model, "reasoning_effort": effort},
            },
        }


@pytest.mark.parametrize("overrides", [
    {"model": "gpt-6.2-sol"},
    {"reasoning_effort": "high"},
    {"fork_turns": "all"},
    {"fork_context": True},
    {"agent_type": "worker"},
    {"message": "Run the tests"},
    {"message": "Security review"},
    {"message": "Continue as discussed"},
])
def test_codex_model_select_preserves_other_native_calls(overrides):
    args = {"task_name": "review", "message": "Review this patch", "fork_turns": "none", **overrides}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}
    assert run("codex", "pre_tool_use", payload, model_select=True) == {}


def test_codex_packet_bound_opaque_spawn_uses_unique_ready_route(product):
    root, _, _ = product
    packet = make_plan(product)
    env = {"AI_GOVERNANCE_CODEX_TASK_PACKET": packet["task_packet"],
           "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": packet["packet_sha256"]}
    args = {"task_name": "counter-improvement", "message": "Carry out the approved unit.",
            "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args, "cwd": str(root)}
    expected = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "updatedInput": {**args, "model": "gpt-6.1-terra", "reasoning_effort": "medium"}}}
    assert run("codex", "pre_tool_use", payload, model_select=True, env_extra=env, cwd=root) == expected
    assert run("codex", "pre_tool_use", payload, model_select=True, cwd=root) == {}
    injected = {**args, "task_packet": packet["task_packet"], "packet_sha256": packet["packet_sha256"]}
    assert run("codex", "pre_tool_use", {**payload, "tool_input": injected}, model_select=True, cwd=root) == {}
    assert run("codex", "pre_tool_use", payload, model_select=True, cwd=root,
               env_extra={**env, "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": "0" * 64}) == {}
    assert run("codex", "pre_tool_use", {**payload, "tool_input": {**args, "task_name": "other"}},
               model_select=True, env_extra=env, cwd=root) == {}
    assert run("codex", "pre_tool_use", {**payload, "tool_input": {**args, "message": "Security review"}},
               model_select=True, env_extra=env, cwd=root) == {}


@pytest.mark.parametrize("tool_name", ["spawn_agent", "collaborationspawn_agent"])
def test_codex_packet_bound_spawn_accepts_recorded_authority_after_t0(product, tool_name):
    root, other_worktree, head = product
    initial = {"stage": "preflight", "operation": "verify_git_head", "role": "tester",
               "tier": "T0", "task": "Verify git status", "risk_level": "L0", "provider": "openai",
               "write_paths": [], "budget_remaining": 1, "depends_on": [],
               "candidates": [{"id": "deterministic", "provider": "openai", "model": "deterministic",
                               "effort": None, "tier": "T0", "allowed": True, "available": True,
                               "estimated_cost": 1}]}
    implementation = route("implement", "implement_patch", "implementer", ["counter.txt"],
                           ("preflight", "tester"))
    packet = materialize_packet(repo_root=root, output_dir=root / "memory" / "bound-route",
        task_id="counter-improvement", requirement="Improve counter", done="Counter improved",
        routes=[initial, implementation], controller_thread_id="main", controller_invocation_id="main-call",
        allowed_paths=("counter.txt",), allowed_profiles=("gpt-6.1-terra",), expected_head=head)
    authority = {"worktree": str(root), "expected_head": head}
    result = advance(Path(packet["task_packet"]), approved_packet_sha256=packet["packet_sha256"],
        authority_binding=authority, authorize=lambda task, item, profile: item["tier"] == "T0",
        dispatch=lambda task, item, profile, attempt: {"status": "COMPLETED", "evidence_ref": "preflight.txt"})
    assert [entry["status"] for entry in result["advance"]["routes"]] == ["COMPLETED", "HOLD"]
    env = {"AI_GOVERNANCE_CODEX_TASK_PACKET": packet["task_packet"],
           "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": packet["packet_sha256"]}
    args = {"task_name": "counter-improvement", "message": "Carry out the approved unit.", "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": args}
    updated = run("codex", "pre_tool_use", payload, model_select=True, env_extra=env, cwd=root)
    assert updated["hookSpecificOutput"]["updatedInput"] == {
        **args, "model": "gpt-6.1-terra", "reasoning_effort": "medium"}

    unrelated_payload = {**payload, "tool_name": "otherspawn_agent"}
    assert run("codex", "pre_tool_use", unrelated_payload, model_select=True, env_extra=env, cwd=root) == {}

    copy_dir = other_worktree / "memory" / "bound-route"
    copy_dir.mkdir(parents=True)
    for source in (Path(packet["task_packet"]), Path(packet["run_state"])):
        shutil.copyfile(source, copy_dir / source.name)
    copied_env = {**env, "AI_GOVERNANCE_CODEX_TASK_PACKET": str(copy_dir / Path(packet["task_packet"]).name)}
    assert run("codex", "pre_tool_use", payload, model_select=True, env_extra=copied_env, cwd=other_worktree) == {}


def test_codex_packet_bound_spawn_rejects_ambiguous_ready_stages(product):
    root, _, _ = product
    packet = make_plan(product, parallel=True)
    env = {"AI_GOVERNANCE_CODEX_TASK_PACKET": packet["task_packet"],
           "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": packet["packet_sha256"]}
    args = {"task_name": "counter-improvement", "message": "Carry out the approved unit.", "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}
    assert run("codex", "pre_tool_use", payload, model_select=True, env_extra=env, cwd=root) == {}


def test_codex_packet_bound_spawn_refuses_stale_head(product):
    root, _, head = product
    packet = make_plan(product)
    path = Path(packet["task_packet"])
    raw = path.read_text(encoding="utf-8")
    assert head in raw
    path.write_text(raw.replace(head, "f" * 40, 1), encoding="utf-8", newline="\n")
    env = {"AI_GOVERNANCE_CODEX_TASK_PACKET": str(path),
           "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": hashlib.sha256(path.read_bytes()).hexdigest()}
    args = {"task_name": "counter-improvement", "message": "Carry out the approved unit.", "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}
    assert run("codex", "pre_tool_use", payload, model_select=True, env_extra=env, cwd=root) == {}


@pytest.mark.parametrize(("original", "replacement"), [
    ('"risk_level": "L1"', '"risk_level": "L2"'),
    ('"allowed": true', '"allowed": false'),
    ('"task": "Deliver implement"', '"task": "security review"'),
    ('"tier": "T2"', '"tier": "T3", "tier": "T2"'),
])
def test_codex_packet_bound_spawn_preserves_high_risk_or_unqualified_route(product, original, replacement):
    root, _, _ = product
    packet = make_plan(product)
    path = Path(packet["task_packet"])
    raw = path.read_text(encoding="utf-8")
    assert original in raw
    path.write_text(raw.replace(original, replacement, 1), encoding="utf-8", newline="\n")
    env = {"AI_GOVERNANCE_CODEX_TASK_PACKET": str(path),
           "AI_GOVERNANCE_CODEX_TASK_PACKET_SHA256": hashlib.sha256(path.read_bytes()).hexdigest()}
    args = {"task_name": "counter-improvement", "message": "Carry out the approved unit.", "fork_turns": "none"}
    payload = {"hook_event_name": "PreToolUse", "tool_name": "spawn_agent", "tool_input": args}
    assert run("codex", "pre_tool_use", payload, model_select=True, env_extra=env, cwd=root) == {}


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


@pytest.mark.parametrize("identifiers,expected", [
    ({"tool_call_id": "call-1"}, "call-1"),
    ({"toolCallId": "call-1"}, "call-1"),
    ({"tool_use_id": "call-1"}, "call-1"),
    ({"toolCall": {"id": "call-1"}}, "call-1"),
    ({"tool_call_id": "call-1", "toolCall": {"id": "call-1"}}, "call-1"),
    ({"tool_call_id": "call-1", "toolCall": {"id": "other"}}, None),
    ({"tool_call_id": True, "toolCall": {"id": "call-1"}}, None),
    ({"tool_call_id": ""}, None),
    ({}, None),
])
def test_post_persists_unambiguous_tool_call_id(tmp_path, identifiers, expected):
    payload = {"conversationId": "native-session", "cwd": str(tmp_path), **identifiers}
    payload.setdefault("toolCall", {})["name"] = "run_command"
    payload["toolResult"] = {"textResultForLlm": "Command exited with code 0"}
    assert run("antigravity", "post_tool_use", payload) == {}

    runtime = tmp_path / "artifacts/runtime"
    target = runtime / "hook-observations/native-session/tool-events.jsonl"
    event = json.loads(target.read_text(encoding="utf-8"))
    assert event.get("tool_call_id") == expected
    assert event["session_id"] == "native-session"
    assert event["worktree"] == str(tmp_path.resolve())
    assert event["exit_code"] is None and event["exit_code_available"] is False
    assert not (runtime / "sessions").exists()


def test_antigravity_post_rejects_duplicate_json_tool_identity(tmp_path):
    payload = {"conversationId": "native-session", "cwd": str(tmp_path), "tool_call_id": "first"}
    raw = (json.dumps(payload)[:-1] + ', "tool_call_id": "second"}').encode()
    assert run("antigravity", "post_tool_use", raw) == {}
    assert not (tmp_path / "artifacts/runtime/hook-observations").exists()


def test_antigravity_post_does_not_bind_conflicting_session_aliases(tmp_path):
    payload = {"conversationId": "native-session", "session_id": "other", "cwd": str(tmp_path),
               "toolCall": {"name": "run_command", "id": "call-1"}}
    assert run("antigravity", "post_tool_use", payload) == {}
    target = tmp_path / "artifacts/runtime/hook-observations/other/tool-events.jsonl"
    event = json.loads(target.read_text(encoding="utf-8"))
    assert "session_id" not in event
    assert "worktree" not in event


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


@pytest.fixture
def codex_shell_rollout(tmp_path):
    home = tmp_path / "codex-home"
    cwd = tmp_path / "consumer"
    cwd.mkdir()
    session = "01a23c62-a975-7822-ba81-941579a9a24a"
    turn = "01a23c62-aa62-7641-a56a-702dca72be52"
    tool = "call_fixture"
    path = home / "sessions/2026/12/03" / f"rollout-2026-12-03T22-50-28-{session}.jsonl"
    path.parent.mkdir(parents=True)
    command = "echo 'Process exited with code 0'; exit 7"
    payload = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": tool,
               "cwd": str(cwd), "session_id": session, "turn_id": turn, "transcript_path": str(path),
               "tool_input": {"command": command}, "tool_response": "Process exited with code 0"}
    lines = [
        {"type": "session_meta", "payload": {"id": session, "session_id": session, "cwd": str(cwd)}},
        {"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                                               "call_id": tool, "arguments": json.dumps({"cmd": command})}},
        {"type": "event_msg", "payload": {"type": "item_completed", "thread_id": session, "turn_id": turn,
                                         "completed_at_ms": time.time_ns() // 1_000_000,
                                         "item": {"id": tool, "type": "CommandExecution", "cwd": cwd.as_uri(),
                                                  "source": "unified_exec_startup", "process_id": "12",
                                                  "command": ["pwsh", "-Command", command], "status": "failed",
                                                  "exit_code": 7, "aggregated_output": "PRIVATE_ROLLOUT_TEXT"}}},
    ]
    return payload, lines, path, {"CODEX_HOME": str(home)}


def run_codex_rollout(payload, lines, path, env, platform="codex"):
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    assert run(platform, "post_tool_use", payload, env_extra=env, cwd=payload["cwd"]) == {}
    target = Path(payload["cwd"]) / "artifacts/runtime/hook-observations" / payload["session_id"] / "tool-events.jsonl"
    event = json.loads(target.read_text(encoding="utf-8"))
    assert event["error_preview"] == ""
    return event


@pytest.mark.parametrize("code", [0, 7, 23, -(2**31), 2**31 - 1])
def test_codex_post_reads_active_native_shell_completion(codex_shell_rollout, code):
    payload, lines, path, env = codex_shell_rollout
    lines[3]["payload"]["item"].update(exit_code=code, status="failed" if code else "completed")
    event = run_codex_rollout(payload, lines, path, env)
    assert event["exit_code"] == code
    assert event["exit_code_available"] is True
    assert event["has_error"] is bool(code)


@pytest.mark.parametrize("field,value", [
    ("exit_code", True), ("exit_code", -1), ("exit_code", 2**31), ("exit_code", "7"),
    ("source", "user_shell"), ("source", "unified_exec_interaction"), ("process_id", None),
    ("status", "declined"), ("status", "completed"), ("type", "FileChange"),
    ("cwd", "file://other-host/consumer"), ("cwd", "file:////other-host/consumer"),
    ("cwd", "file:."), ("id", "another_tool"),
    ("command", ["pwsh", "-Command", "exit 7"]),
])
def test_codex_post_rejects_unusable_completion(codex_shell_rollout, field, value):
    payload, lines, path, env = codex_shell_rollout
    lines[3]["payload"]["item"][field] = value
    event = run_codex_rollout(payload, lines, path, env)
    assert event["exit_code"] is None and event["exit_code_available"] is False


@pytest.mark.parametrize("mutate", [
    lambda p, r: r[0]["payload"].update(id="another-session"),
    lambda p, r: r[0]["payload"].update(session_id="another-session"),
    lambda p, r: r[0]["payload"].update(cwd=str(Path(p["cwd"]).parent)),
    lambda p, r: r[0]["payload"].update(cwd="."),
    lambda p, r: r.append(r[0]),
    lambda p, r: r[3]["payload"].update(thread_id="another-session"),
    lambda p, r: r[3]["payload"].update(turn_id="another-turn"),
    lambda p, r: r[3]["payload"].update(completed_at_ms=time.time_ns() // 1_000_000 - 20_000),
    lambda p, r: r[3]["payload"].update(completed_at_ms=time.time_ns() // 1_000_000 + 20_000),
    lambda p, r: r.append(r[3]),
    lambda p, r: r.insert(3, r[2]),
    lambda p, r: r[2]["payload"].update(name="write_stdin"),
    lambda p, r: r.pop(2),
    lambda p, r: r.append({"type": "response_item", "payload": {"type": "function_call_output", "call_id": p["tool_use_id"]}}),
    lambda p, r: r.append({"type": "event_msg", "payload": {"type": "task_complete", "turn_id": p["turn_id"]}}),
    lambda p, r: p.update(tool_input=json.dumps(p["tool_input"])),
    lambda p, r: p.update(tool_input={"command": "exit 23"}),
    lambda p, r: p.update(hook_event_name="PreToolUse"),
], ids=["header-session", "header-second-session", "header-cwd", "header-relative-cwd", "duplicate-header",
        "record-thread", "record-turn", "stale", "future",
        "duplicate-completion", "duplicate-call", "wrong-call", "missing-call", "consumed-call", "ended-turn",
        "text-input", "different-command", "different-hook-event"])
def test_codex_post_rejects_unbound_or_replayed_completion(codex_shell_rollout, mutate):
    payload, lines, path, env = codex_shell_rollout
    mutate(payload, lines)
    event = run_codex_rollout(payload, lines, path, env)
    assert event["exit_code"] is None and event["exit_code_available"] is False


@pytest.mark.parametrize("kind", ["outside", "wrong-layout", "directory-link", "hardlink", "oversize", "malformed"])
def test_codex_post_rejects_invalid_rollout_file(codex_shell_rollout, kind, tmp_path):
    payload, lines, path, env = codex_shell_rollout
    valid_native_bytes = "".join(json.dumps(line) + "\n" for line in lines)
    if kind == "outside":
        payload["transcript_path"] = str(tmp_path / path.name)
        Path(payload["transcript_path"]).write_text(valid_native_bytes, encoding="utf-8")
    elif kind == "wrong-layout":
        variant = path.parent.parent / path.name
        variant.write_text(valid_native_bytes, encoding="utf-8")
        payload["transcript_path"] = str(variant)
    elif kind == "directory-link":
        target = tmp_path / "unrelated"
        target.mkdir()
        path.parent.rmdir()
        if os.name == "nt":
            link = subprocess.run(["cmd", "/c", "mklink", "/J", str(path.parent), str(target)], capture_output=True)
            assert link.returncode == 0, link.stderr
        else:
            path.parent.symlink_to(target, target_is_directory=True)
    elif kind == "hardlink":
        target = tmp_path / path.name
        target.write_text(valid_native_bytes, encoding="utf-8")
        os.link(target, path)
    elif kind == "oversize":
        lines.append({"type": "response_item", "payload": {"message": "x" * (2 * 1024 * 1024)}})
    else:
        lines.append(None)
    event = run_codex_rollout(payload, lines, path, env)
    assert event["exit_code"] is None and event["exit_code_available"] is False


def test_codex_post_explicit_structured_response_precedes_rollout(codex_shell_rollout):
    payload, lines, path, env = codex_shell_rollout
    payload.update(tool_response={"exit_code": 0})
    event = run_codex_rollout(payload, lines, path, env)
    assert event["exit_code"] == 0 and event["has_error"] is False


def test_other_platform_ignores_codex_rollout(codex_shell_rollout):
    event = run_codex_rollout(*codex_shell_rollout, platform="vscode")
    assert event["exit_code"] is None and event["exit_code_available"] is False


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


@pytest.mark.parametrize("platform", ["claude", "copilot", "vscode"])
@pytest.mark.parametrize("extra,code", [
    ({"exit_code": 7}, 7), ({"exitCode": 8}, 8),
    ({"tool_response": {"exit_code": 9}}, 9),
    ({"tool_response": {"exitCode": 10}}, 10),
    ({"result": {"exitCode": 11}}, 11), ({"error_code": 12}, None),
    ({}, None), ({"exit_code": True}, None), ({"exitCode": "1"}, None),
])
def test_failure_records_error_and_exit_code(tmp_path, platform, extra, code):
    session = tmp_path / "artifacts/runtime/sessions/safe"
    session.mkdir(parents=True)
    marker = session / "marker"
    marker.write_text("unchanged", encoding="utf-8")
    payload = {"cwd": str(tmp_path), "session_id": "safe", "tool_name": "Bash", **extra}
    assert run(platform, "post_tool_use_failure", payload) == {}
    path = tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl"
    event = json.loads(path.read_text(encoding="utf-8"))
    assert event["event"] == "post_tool_use_failure" and event["has_error"] is True
    assert event["exit_code"] == code and event["exit_code_available"] is (code is not None)
    assert marker.read_text(encoding="utf-8") == "unchanged"
    assert list(session.iterdir()) == [marker]


@pytest.mark.parametrize("extra", [
    {"error": "x" * 300}, {"tool_error": "x" * 300},
    {"message": "x" * 300}, {"reason": "x" * 300},
    {"tool_response": {"stderr": "x" * 300}},
])
def test_failure_preview_bounded(tmp_path, extra):
    assert run("claude", "post_tool_use_failure", {"cwd": str(tmp_path), "session_id": "safe", **extra}) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["error_preview"] == "x" * 240


def test_post_nonzero_exit_code_is_error(tmp_path):
    assert run("claude", "post_tool_use", {"cwd": str(tmp_path), "session_id": "safe", "tool_name": "Bash", "exit_code": 3}) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["event"] == "post_tool_use" and event["has_error"] is True
    assert event["exit_code"] == 3 and event["exit_code_available"] is True


@pytest.mark.parametrize("extra", [
    {"exit_code": 0, "exitCode": 7},
    {"exit_code": 0, "exitCode": "7"},
    {"exit_code": 0, "tool_response": {"exitCode": True}},
    {"result": {"exit_code": []}},
    {"exit_code": 0, "tool_response": {"exitCode": 7}},
    {"result": {"exit_code": 7, "exitCode": 0}},
])
def test_conflicting_structured_exit_codes_fail_closed(tmp_path, extra):
    payload = {"cwd": str(tmp_path), "session_id": "safe", "tool_name": "run_command", **extra}
    run("antigravity", "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] is None and event["exit_code_available"] is False
    assert event["exit_code_conflict"] is True and event["has_error"] is True


@pytest.mark.parametrize("code", [0, 7])
def test_copilot_shell_result_exit_code(tmp_path, code):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "powershell",
               "toolResult": {"resultType": "success", "textResultForLlm":
                              f"\n<shellId: 0 completed with exit code {code}>"}}
    assert run("copilot", "post_tool_use", payload) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == code and event["exit_code_available"] is True
    assert event["has_error"] is (code != 0)
    if code:
        assert "exit code 7" in event["error_preview"]


def test_copilot_result_type_failure(tmp_path):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "powershell",
               "toolResult": {"resultType": "failure", "textResultForLlm": " failed "}}
    assert run("copilot", "post_tool_use", payload) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["has_error"] is True and event["error_preview"] == "failed"


def test_claude_failure_error_exit_code(tmp_path):
    payload = {"session_id": "safe", "cwd": str(tmp_path), "tool_name": "Bash", "error": "Exit code 7"}
    assert run("claude", "post_tool_use_failure", payload) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == 7 and event["exit_code_available"] is True
    assert event["has_error"] is True


@pytest.mark.parametrize(("platform", "name", "text", "expected"), [
    ("copilot", "view", "<shellId: 0 completed with exit code 7>", None),
    ("copilot", "powershell", "ordinary output completed with exit code 7", None),
    ("copilot", "powershell", "<shellId: 0 completed with exit code 7>\nordinary output", None),
    ("copilot", "powershell", "printed completed with exit code 7\n<shellId: 0 completed with exit code 0>", 0),
    ("copilot", "powershell", "<shellId: 0 completed with exit code 0>\n<shellId: 1 completed with exit code 7>", 7),
    ("vscode", "powershell", "<shellId: 0 completed with exit code 7>", None),
])
def test_only_copilot_shell_terminal_footer_is_exit_code(tmp_path, platform, name, text, expected):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": name,
               "toolResult": {"resultType": "success", "textResultForLlm": text}}
    run(platform, "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == expected
    assert event["exit_code_available"] is (expected is not None)
    assert event["has_error"] is (expected is not None and expected != 0)


@pytest.mark.parametrize(("name", "message", "expected"), [
    ("Read", "Exit code 7", None), ("Bash", "File contains Exit code 7", None),
    ("Bash", "Exit code 7\nstdout: completed", None), ("Bash", "Exit code 7", 7),
])
def test_claude_failure_code_requires_shell_and_exact_message(tmp_path, name, message, expected):
    payload = {"session_id": "safe", "cwd": str(tmp_path), "tool_name": name, "error": message}
    run("claude", "post_tool_use_failure", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == expected
    assert event["has_error"] is True


def test_failure_evidence_wins_over_zero_footer(tmp_path):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "powershell",
               "toolResult": {"resultType": "failure", "textResultForLlm": "<shellId: 0 completed with exit code 0>"}}
    run("copilot", "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == 0 and event["has_error"] is True


def test_non_shell_exit_field_is_not_a_process_exit_status(tmp_path):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "view", "exit_code": 7}
    run("copilot", "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] is None and event["exit_code_available"] is False


def test_structured_shell_exit_precedes_footer(tmp_path):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "powershell", "exitCode": 7,
               "toolResult": {"resultType": "success", "textResultForLlm": "<shellId: 0 completed with exit code 0>"}}
    run("copilot", "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] == 7 and event["has_error"] is True


def test_error_code_is_failure_evidence_not_a_shell_status(tmp_path):
    payload = {"sessionId": "safe", "cwd": str(tmp_path), "toolName": "view", "error_code": 7}
    run("copilot", "post_tool_use", payload)
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/tool-events.jsonl").read_text(encoding="utf-8"))
    assert event["exit_code"] is None and event["exit_code_available"] is False
    assert event["has_error"] is True


@pytest.mark.parametrize("platform", ["codex", "claude", "copilot", "vscode"])
@pytest.mark.parametrize("event_type", ["permission_request", "permission_denied"])
def test_permission_is_observation_only(tmp_path, platform, event_type):
    session = tmp_path / "artifacts/runtime/sessions/safe"
    session.mkdir(parents=True)
    marker = session / "marker"
    marker.write_text("unchanged", encoding="utf-8")
    payload = {"cwd": str(tmp_path), "session_id": "safe", "tool_name": "Bash",
               "decision": "allow", "reason": "r" * 300}
    assert run(platform, event_type, payload, guard=True) == {}
    path = tmp_path / "artifacts/runtime/hook-observations/safe/permission-events.jsonl"
    event = json.loads(path.read_text(encoding="utf-8"))
    assert event["event"] == event_type and event["platform"] == platform
    assert event["session_id"] == "safe" and event["tool_name"] == "Bash"
    assert event["decision"] == "allow" and event["auto_approved"] is False
    assert event["reason_preview"] == "r" * 240 and event["timestamp"]
    assert event["handler_elapsed_ms"] >= 0
    assert marker.read_text(encoding="utf-8") == "unchanged" and list(session.iterdir()) == [marker]


def test_permission_missing_decision(tmp_path):
    assert run("codex", "permission_request", {"cwd": str(tmp_path), "session_id": "safe"}) == {}
    event = json.loads((tmp_path / "artifacts/runtime/hook-observations/safe/permission-events.jsonl").read_text(encoding="utf-8"))
    assert event["decision"] is None and event["reason_preview"] == ""


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
@pytest.mark.parametrize("event_type", ["post_tool_use_failure", "permission_request", "permission_denied"])
@pytest.mark.parametrize("link_at", ["observations", "session"])
@pytest.mark.parametrize("destination", ["sessions", "outside"])
def test_new_events_reject_junctions(tmp_path, event_type, link_at, destination):
    root = tmp_path / "root"
    runtime = root / "artifacts/runtime"
    sessions = runtime / "sessions"
    sessions.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target = sessions if destination == "sessions" else outside
    observations = runtime / "hook-observations"
    link = observations if link_at == "observations" else observations / "safe"
    link.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    assert result.returncode == 0, result.stderr
    assert run("claude", event_type, {"cwd": str(root), "session_id": "safe"}) == {}
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("event_type", ["post_tool_use_failure", "permission_request", "permission_denied"])
def test_new_events_fail_open_on_invalid_input(event_type):
    assert run("antigravity", event_type, b"{") == {}
