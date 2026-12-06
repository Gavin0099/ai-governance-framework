from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from runtime_hooks.adapters import shared_lifecycle_ext as bridge
from runtime_hooks.core import memory_delivery


SCRIPT = Path(bridge.__file__).resolve()
COMPACT_EVENTS = ("pre_compact", "post_compact")
OBSERVATION_LOGS = (
    ("pre_compact", "compact-events.jsonl"),
    ("post_compact", "compact-events.jsonl"),
    ("task_created", "task-events.jsonl"),
    ("task_completed", "task-events.jsonl"),
    ("teammate_idle", "task-events.jsonl"),
    ("worktree_create", "worktree-events.jsonl"),
    ("worktree_remove", "worktree-events.jsonl"),
    ("instructions_loaded", "config-events.jsonl"),
    ("config_change", "config-events.jsonl"),
)


def invoke(root, event, payload, platform="claude", extra=(), env=None):
    variables = os.environ.copy()
    variables.pop("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", None)
    variables.update(env or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--platform", platform, "--event", event, *extra],
        input=payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root, env=variables, check=False,
    )


def read_records(root, filename):
    path = root / "artifacts/runtime/hook-observations/session" / filename
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def assert_record(record, event, platform="claude", **details):
    assert datetime.fromisoformat(record["timestamp"]).utcoffset() == timezone.utc.utcoffset(None)
    assert record["handler_elapsed_ms"] >= 0
    assert record == {"timestamp": record["timestamp"], "platform": platform,
                      "event": event, "session_id": "session", **details,
                      "handler_elapsed_ms": record["handler_elapsed_ms"]}


@pytest.mark.parametrize("event", ["subagent_start", "subagent_stop"])
@pytest.mark.parametrize("camel", [True, False])
def test_events_write_under_parent(tmp_path, event, camel):
    values = {"session_id": "session", "agent_id": "agent", "parent_agent_id": "parent",
              "agent_type": "助手", "model": "model", "cwd": str(tmp_path)}
    if camel:
        values = {"sessionId": "session", "agentId": "agent", "parentAgentId": "parent",
                  "agentType": "助手", "model": "model", "cwd": str(tmp_path)}
    result = invoke(tmp_path, event, values)
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    path = tmp_path / "artifacts/runtime/hook-observations/parent/subagent-events.jsonl"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert (record["event"], record["session_id"], record["agent_id"],
            record["parent_agent_id"], record["agent_type"], record["model"]) == (
                event, "session", "agent", "parent", "助手", "model")
    assert record["timestamp"] and record["handler_elapsed_ms"] >= 0


def test_traversal_is_rejected(tmp_path):
    result = invoke(tmp_path, "subagent_start", {"cwd": str(tmp_path), "parentAgentId": "../evil"})
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
@pytest.mark.parametrize("escape_at", ["observations", "target"])
def test_junction_escape_is_rejected(tmp_path, escape_at):
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "workspace"
    observations = root / "artifacts/runtime/hook-observations"
    if escape_at == "observations":
        observations.parent.mkdir(parents=True)
        link = observations
    else:
        observations.mkdir(parents=True)
        link = observations / "parent"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                   check=True, capture_output=True)
    result = invoke(root, "subagent_start", {"cwd": str(root), "parentAgentId": "parent"})
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
@pytest.mark.parametrize("event,filename", (("subagent_start", "subagent-events.jsonl"), *OBSERVATION_LOGS))
@pytest.mark.parametrize("junction_at", ["observations", "session", "sessions"])
def test_observation_and_sessions_junctions_stay_isolated(tmp_path, event, filename, junction_at):
    sessions = tmp_path / "artifacts/runtime/sessions"
    observations = sessions.parent / "hook-observations"
    if junction_at == "sessions":
        protected = observations / "session"
        link = sessions
        destination = protected
    else:
        protected = sessions / "session"
        link = observations if junction_at == "observations" else observations / "session"
        destination = sessions if junction_at == "observations" else protected
    protected.mkdir(parents=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    envelope = protected / "session-envelope.json"
    envelope.write_bytes(b"existing session data")
    log = protected / filename
    log.write_bytes(b"existing log")
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(destination)],
                   check=True, capture_output=True)

    result = invoke(tmp_path, event, {"session_id": "session"})
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert set(protected.iterdir()) == {envelope, log}
    assert envelope.read_bytes() == b"existing session data"
    assert log.read_bytes() == b"existing log"


def test_observation_does_not_touch_session_directory(tmp_path):
    session_dir = tmp_path / "artifacts/runtime/sessions/session"
    session_dir.mkdir(parents=True)
    envelope = session_dir / "session-envelope.json"
    envelope.write_text('{"session_id":"session"}', encoding="utf-8")
    before = envelope.read_bytes()
    result = invoke(tmp_path, "subagent_start", {"sessionId": "session", "cwd": str(tmp_path)})
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert list(session_dir.iterdir()) == [envelope]
    assert envelope.read_bytes() == before
    assert (tmp_path / "artifacts/runtime/hook-observations/session/subagent-events.jsonl").is_file()


@pytest.mark.parametrize("event", ["subagent_start", "subagent_stop"])
def test_codex_events_preserve_fields_without_touching_sessions(tmp_path, event):
    sessions = tmp_path / "artifacts/runtime/sessions"
    sessions.mkdir(parents=True)
    envelope = sessions / "existing.json"
    envelope.write_bytes(b"existing session data")
    payload = {"cwd": str(tmp_path), "session_id": "session", "agent_id": "agent",
               "parent_agent_id": "parent", "agent_type": "reviewer",
               "agent_name": "review", "model": "model"}
    result = invoke(tmp_path, event, payload, platform="codex")
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    path = tmp_path / "artifacts/runtime/hook-observations/parent/subagent-events.jsonl"
    record = json.loads(path.read_text(encoding="utf-8"))
    for key in ("agent_id", "parent_agent_id", "agent_type", "agent_name", "model"):
        assert record[key] == payload[key]
    assert record["platform"] == "codex" and record["event"] == event
    assert record["handler_elapsed_ms"] >= 0
    assert list(sessions.iterdir()) == [envelope]
    assert envelope.read_bytes() == b"existing session data"


@pytest.mark.parametrize("name_field", ["agentName", "agentDisplayName"])
def test_copilot_native_agent_name_is_recorded(tmp_path, name_field):
    payload = {"sessionId": "session", name_field: "security-review", "cwd": str(tmp_path)}
    result = invoke(tmp_path, "subagent_start", payload, platform="copilot")
    assert result.returncode == 0 and json.loads(result.stdout) == {}
    path = tmp_path / "artifacts/runtime/hook-observations/session/subagent-events.jsonl"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["agent_type"] == record["agent_name"] == "security-review"


@pytest.mark.parametrize("event", COMPACT_EVENTS)
@pytest.mark.parametrize("platform", ["claude", "codex"])
def test_disabled_delivery_does_not_call_engine(monkeypatch, tmp_path, platform, event):
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", lambda *a: pytest.fail("called"))
    assert run_main(monkeypatch, tmp_path, platform, [], event=event, payload={"source": "auto"}) == {}
    record, = read_records(tmp_path, "compact-events.jsonl")
    assert_record(record, event, platform, trigger="auto", memory_delivered=False,
                  context_emitted=False, notification_only=(platform, event) != ("claude", "pre_compact"))


def run_main(monkeypatch, root, platform, extra, *, event, payload=None, plain_output=False):
    values = {"cwd": str(root), "session_id": "session", **(payload or {})}
    input_stream = io.TextIOWrapper(io.BytesIO(json.dumps(values).encode()), encoding="utf-8")
    output = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", input_stream)
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(output, encoding="cp1252", write_through=True))
    assert bridge.main(["--platform", platform, "--event", event, *extra]) == 0
    text = output.getvalue().decode("utf-8")
    return text if plain_output else json.loads(text)


@pytest.mark.parametrize("event", COMPACT_EVENTS)
@pytest.mark.parametrize("platform", ["claude", "codex", "copilot", "vscode"])
@pytest.mark.parametrize("enable_by_env", [False, True])
def test_enabled_compact_hook_uses_supported_output_and_never_claims_delivery(
    monkeypatch, tmp_path, platform, enable_by_env, event
):
    calls = []
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda root: calls.append(root) or {"inject": True, "payload": "狀態"})
    if enable_by_env:
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    else:
        monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    emits_context = platform == "claude" and event == "pre_compact"
    result = run_main(
        monkeypatch, tmp_path, platform, [] if enable_by_env else ["--enable-memory-delivery"],
        event=event, payload={"trigger": "manual", "source": "auto"}, plain_output=emits_context,
    )
    assert result == ("狀態\n" if emits_context else {})
    assert calls == ([tmp_path.resolve()] if emits_context else [])
    record, = read_records(tmp_path, "compact-events.jsonl")
    assert_record(record, event, platform, trigger="manual", memory_delivered=False,
                  context_emitted=emits_context, notification_only=not emits_context)


@pytest.mark.parametrize("delivery_result", [None, {"inject": True, "payload": ""},
                                             {"inject": False, "payload": "not delivered"}])
def test_claude_pre_compact_empty_or_exception_is_fail_open(monkeypatch, tmp_path, delivery_result):
    def delivery(root):
        if delivery_result is None:
            raise RuntimeError("failure")
        return delivery_result
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", delivery)
    assert run_main(monkeypatch, tmp_path, "claude", ["--enable-memory-delivery"], event="pre_compact") == {}
    record, = read_records(tmp_path, "compact-events.jsonl")
    assert_record(record, "pre_compact", "claude", trigger=None, memory_delivered=False,
                  context_emitted=False, notification_only=False)


def test_observation_io_failure_preserves_claude_compact_instructions(monkeypatch, tmp_path):
    path = tmp_path / "artifacts/runtime/hook-observations/session/compact-events.jsonl"
    path.mkdir(parents=True)
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda root: {"inject": True, "payload": "context"})
    assert run_main(monkeypatch, tmp_path, "claude", ["--enable-memory-delivery"], event="pre_compact",
                    plain_output=True) == "context\n"
    assert list(path.iterdir()) == []


def test_claude_pre_compact_stdout_failure_records_no_emission(monkeypatch, tmp_path):
    class BrokenPipe:
        @property
        def buffer(self):
            raise BrokenPipeError("stdout closed")

    payload = {"cwd": str(tmp_path), "session_id": "session"}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode())))
    monkeypatch.setattr(sys, "stdout", BrokenPipe())
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda root: {"inject": True, "payload": "context"})

    assert bridge.main(["--platform", "claude", "--event", "pre_compact", "--enable-memory-delivery"]) == 0
    record, = read_records(tmp_path, "compact-events.jsonl")
    assert_record(record, "pre_compact", "claude", trigger=None, memory_delivered=False,
                  context_emitted=False, notification_only=False)


def test_compact_observations_append_in_session_order(tmp_path):
    for event in COMPACT_EVENTS:
        result = invoke(tmp_path, event, {"sessionId": "session", "parentAgentId": "other"}, platform="codex")
        assert result.returncode == 0 and result.stdout == b"{}\n"
    records = read_records(tmp_path, "compact-events.jsonl")
    assert [record["event"] for record in records] == list(COMPACT_EVENTS)
    for record in records:
        assert_record(record, record["event"], "codex", trigger=None, memory_delivered=False,
                      context_emitted=False, notification_only=True)


@pytest.mark.parametrize("event,payload,expected", [
    ("task_created", {"task_id": "t1", "subject": "書" * 241, "status": "open", "teammate_id": "a1"},
     {"task_id": "t1", "subject": "書" * 240, "status": "open", "teammate_id": "a1"}),
    ("task_completed", {"taskId": "t2", "title": "review", "state": "done", "teammateId": "a2"},
     {"task_id": "t2", "subject": "review", "status": "done", "teammate_id": "a2"}),
    ("teammate_idle", {"id": "t3", "task_subject": "handoff", "agent_id": "a3"},
     {"task_id": "t3", "subject": "handoff", "status": None, "teammate_id": "a3"}),
])
def test_task_observation(tmp_path, event, payload, expected):
    result = invoke(tmp_path, event, {"sessionId": "session", **payload})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    record, = read_records(tmp_path, "task-events.jsonl")
    assert_record(record, event, **expected)


@pytest.mark.parametrize("event,payload", [
    ("worktree_create", {"worktree_path": "trees/topic", "branch": "topic"}),
    ("worktree_create", {"worktreePath": "trees/topic", "branch_name": "topic"}),
    ("worktree_remove", {"path": "trees/topic", "branchName": "topic"}),
])
def test_worktree_observation(tmp_path, event, payload):
    result = invoke(tmp_path, event, {"session_id": "session", **payload})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    record, = read_records(tmp_path, "worktree-events.jsonl")
    assert_record(record, event, worktree_path="trees/topic", branch="topic")
    assert not (tmp_path / "trees").exists()


@pytest.mark.parametrize("event,payload,file_path,change_type", [
    ("instructions_loaded", {"file_path": "CLAUDE.md", "change_type": "startup"}, "CLAUDE.md", "startup"),
    ("instructions_loaded", {"filePath": "AGENTS.md", "reason": "reload"}, "AGENTS.md", "reload"),
    ("config_change", {"path": "settings.json", "source": "project"}, "settings.json", "project"),
    ("config_change", {"source": "user"}, "user", "user"),
])
def test_config_observation(tmp_path, event, payload, file_path, change_type):
    result = invoke(tmp_path, event, {"session_id": "session", **payload})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    record, = read_records(tmp_path, "config-events.jsonl")
    assert_record(record, event, file_path=file_path, change_type=change_type)


@pytest.mark.parametrize("event,filename", OBSERVATION_LOGS)
def test_new_observations_do_not_touch_existing_sessions(tmp_path, event, filename):
    sessions = tmp_path / "artifacts/runtime/sessions/session"
    sessions.mkdir(parents=True)
    envelope = sessions / "session-envelope.json"
    envelope.write_bytes(b"existing session data")
    result = invoke(tmp_path, event, {"session_id": "session"})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert read_records(tmp_path, filename)[0]["event"] == event
    assert list(sessions.iterdir()) == [envelope]
    assert envelope.read_bytes() == b"existing session data"


@pytest.mark.parametrize("event,filename", OBSERVATION_LOGS)
def test_new_observation_write_failure_is_fail_open(tmp_path, event, filename):
    target = tmp_path / "artifacts/runtime/hook-observations/session" / filename
    target.mkdir(parents=True)
    result = invoke(tmp_path, event, {"session_id": "session"})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("event", [event for event, _ in OBSERVATION_LOGS])
def test_new_observations_require_safe_session_id(tmp_path, event):
    result = invoke(tmp_path, event, {"session_id": "../escape", "parent_agent_id": "valid-parent"})
    assert result.returncode == 0 and result.stdout == b"{}\n"
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("event", ["subagent_start", "post_compact", "task_created", "worktree_create", "config_change"])
def test_malformed_json_and_cp1252_environment(tmp_path, event):
    result = invoke(tmp_path, event, b"{", env={"PYTHONIOENCODING": "cp1252"})
    assert result.returncode == 0 and result.stdout == b"{}\n"


def test_stdout_failure_is_suppressed(monkeypatch):
    class Broken:
        @property
        def buffer(self):
            raise OSError("closed")
    monkeypatch.setattr(sys, "stdout", Broken())
    bridge._emit({"message": "狀態"})
