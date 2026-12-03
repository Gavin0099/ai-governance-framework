"""Subprocess contracts for the optional Antigravity hooks."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools.shared_closeout_ownership import _initial

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "runtime_hooks" / "adapters" / "antigravity"


def invoke(hook, data, *, cp1252=False):
    env = os.environ.copy()
    if cp1252:
        env["PYTHONIOENCODING"] = "cp1252"
    return subprocess.run([sys.executable, str(HOOKS / hook)], input=data,
                          capture_output=True, env=env, check=False)


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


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
    assert json.loads(path.read_text(encoding="utf-8")) == payload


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
