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


def invoke(root, event, payload, platform="claude", extra=(), env=None):
    variables = os.environ.copy()
    variables.pop("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", None)
    variables.update(env or {})
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--platform", platform, "--event", event, *extra],
        input=payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8"),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=root, env=variables, check=False,
    )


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
def test_observations_junction_to_sessions_is_rejected(tmp_path):
    sessions = tmp_path / "artifacts/runtime/sessions"
    sessions.mkdir(parents=True)
    envelope = sessions / "existing.json"
    envelope.write_bytes(b"existing session data")
    observations = sessions.parent / "hook-observations"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(observations), str(sessions)],
                   check=True, capture_output=True)

    result = invoke(tmp_path, "subagent_start", {"cwd": str(tmp_path), "parentAgentId": "parent"})

    assert result.returncode == 0 and json.loads(result.stdout) == {}
    assert list(sessions.iterdir()) == [envelope]
    assert envelope.read_bytes() == b"existing session data"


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


@pytest.mark.parametrize("platform", ["claude", "codex"])
def test_disabled_delivery_does_not_call_engine(monkeypatch, tmp_path, platform):
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", lambda *a: pytest.fail("called"))
    assert run_main(monkeypatch, tmp_path, platform, []) == {}


def run_main(monkeypatch, root, platform, extra):
    input_stream = io.TextIOWrapper(io.BytesIO(json.dumps({"cwd": str(root)}).encode()), encoding="utf-8")
    output = io.BytesIO()
    monkeypatch.setattr(sys, "stdin", input_stream)
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(output, encoding="cp1252", write_through=True))
    assert bridge.main(["--platform", platform, "--event", "pre_compact", *extra]) == 0
    return json.loads(output.getvalue().decode("utf-8"))


@pytest.mark.parametrize("platform", ["claude", "codex", "copilot", "vscode"])
@pytest.mark.parametrize("enable_by_env", [False, True])
def test_enabled_delivery_format_and_utf8(monkeypatch, tmp_path, platform, enable_by_env):
    calls = []
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda root: calls.append(root) or {"inject": True, "payload": "狀態"})
    if enable_by_env:
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    else:
        monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    result = run_main(monkeypatch, tmp_path, platform, [] if enable_by_env else ["--enable-memory-delivery"])
    expected = {"additionalContext": "狀態"}
    if platform in ("claude", "codex"):
        expected = {"hookSpecificOutput": {"hookEventName": "PreCompact", **expected}}
    if platform == "vscode":
        expected = {}
    assert result == expected and calls == ([] if platform == "vscode" else [tmp_path.resolve()])


@pytest.mark.parametrize("platform", ["claude", "codex"])
@pytest.mark.parametrize("failure", [False, True])
def test_delivery_empty_or_exception_is_fail_open(monkeypatch, tmp_path, failure, platform):
    def delivery(root):
        if failure:
            raise RuntimeError("failure")
        return {"inject": False, "payload": ""}
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", delivery)
    assert run_main(monkeypatch, tmp_path, platform, ["--enable-memory-delivery"]) == {}


def test_malformed_json_and_cp1252_environment(tmp_path):
    result = invoke(tmp_path, "subagent_start", b"{", env={"PYTHONIOENCODING": "cp1252"})
    assert result.returncode == 0 and result.stdout == b"{}\n"


def test_stdout_failure_is_suppressed(monkeypatch):
    class Broken:
        @property
        def buffer(self):
            raise OSError("closed")
    monkeypatch.setattr(sys, "stdout", Broken())
    bridge._emit({"message": "狀態"})
