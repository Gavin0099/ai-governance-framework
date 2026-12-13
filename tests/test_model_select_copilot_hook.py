"""Copilot CLI userPromptTransformed route hint (MS-F2)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from runtime_hooks.adapters.copilot import model_route_hint as hint

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "runtime_hooks" / "adapters" / "copilot" / "model_route_hint.py"


def _payload(prompt, transformed=None):
    return {"prompt": prompt, "transformedPrompt": prompt if transformed is None else transformed}


def test_task_prompt_appends_route_to_the_model_facing_prompt():
    out = hint.transform(_payload("fix the failing unit test bug in parser",
                                  "<current_datetime>x</current_datetime>\n\nfix the failing unit test bug in parser"))
    text = out["modifiedTransformedPrompt"]
    assert text.startswith("<current_datetime>x</current_datetime>")
    assert "[Model Select] This request routes to T2" in text
    assert "`task` tool" in text and "Agent tool" not in text


def test_routed_effort_is_explicit_in_task_tool_call():
    for prompt, tier, profile, effort in (
        ("summarize this document", "T1", "claude-haiku-5.5", "medium"),
        ("fix the failing unit test bug in parser", "T2", "gemini-4-hydrogen", "medium"),
        ("security review of the boundary validator", "T3", "gemini-4-neon", "high"),
    ):
        text = hint.transform(_payload(prompt))["modifiedTransformedPrompt"]
        assert f"routes to {tier} -> `{profile}` at effort `{effort}`" in text
        assert f"with the `task` tool and model `{profile}`, and `reasoning_effort` `{effort}`" in text


def test_t0_does_not_instruct_task_or_reasoning_effort():
    text = hint.transform(_payload("run the tests"))["modifiedTransformedPrompt"]
    assert "routes to T0" in text
    assert "`task` tool" not in text and "reasoning_effort" not in text


def test_route_without_effort_keeps_model_only_instruction(monkeypatch):
    from governance_tools import model_select_dispatch

    monkeypatch.setattr(model_select_dispatch, "select_route", lambda *a: {"effective_profile": "example"})
    text = hint._route_hint("fix the parser bug")
    assert "with the `task` tool and model `example`" in text
    assert "reasoning_effort" not in text


def test_no_signal_prompt_leaves_the_prompt_unchanged():
    assert hint.transform(_payload("ok")) == {}


def test_native_dispatch_is_not_redelegated(monkeypatch):
    base = _payload("fix the failing unit test bug in parser")
    for fields in ({"selectedModel": "fusion"}, {"model": "Auto"}, {"fusionTier": "high"},
                   {"autoTier": "balance"}, {"model": "claude-sonnet-5.5"}):
        out = hint.transform({**base, **fields})
        assert "task` tool" not in str(out) and "gemini-4-hydrogen" not in str(out)
    # A missing platform identity does not grant permission to delegate.
    text = hint.transform(base)["modifiedTransformedPrompt"]
    assert "hand the work to a subagent" not in text
    assert "manual" in text and "Fusion" in text
    monkeypatch.setenv("AI_GOVERNANCE_COPILOT_ROUTED", "1")
    assert hint.transform(base) == {}
    assert "routes to T0" in hint.transform(_payload("run the tests"))["modifiedTransformedPrompt"]


def test_subagent_payload_is_skipped_to_prevent_recursive_delegation():
    for field in ("agentId", "parentAgentId", "agent_id", "parent_agent_id"):
        payload = {**_payload("fix the failing unit test bug in parser"), field: "sub-1"}
        assert hint.transform(payload) == {}


def test_malformed_payload_is_a_no_op():
    assert hint.transform({}) == {}
    assert hint.transform({"prompt": 1, "transformedPrompt": 2}) == {}


def test_hook_process_emits_modified_transformed_prompt():
    done = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(_payload("fix the bug in parser")).encode(),
                          capture_output=True)
    assert done.returncode == 0
    assert "modifiedTransformedPrompt" in json.loads(done.stdout)


def test_hook_process_never_blocks_on_bad_input():
    done = subprocess.run([sys.executable, str(SCRIPT)], input=b"not json", capture_output=True)
    assert done.returncode == 0 and done.stdout == b""


def test_install_writes_a_bom_free_user_prompt_transformed_hook_and_is_idempotent(tmp_path):
    from governance_tools import model_select_hooks as hooks

    assert hooks.verify_copilot(tmp_path, ROOT)["state"] == "NOT_INSTALLED"
    assert hooks.install_copilot(tmp_path, ROOT)["status"] == "installed"
    path = tmp_path / ".github" / "hooks" / "model-select-route.json"
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    entry = json.loads(raw)["hooks"]["userPromptTransformed"][0]
    assert entry["type"] == "command" and entry["powershell"].endswith("copilot/model_route_hint.py")
    assert hooks.verify_copilot(tmp_path, ROOT)["installed"] is True
    assert hooks.install_copilot(tmp_path, ROOT)["status"] == "already_installed"


def test_verify_flags_a_bom_file_as_unreadable(tmp_path):
    from governance_tools import model_select_hooks as hooks

    path = tmp_path / ".github" / "hooks" / "model-select-route.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xef\xbb\xbf{}")
    assert hooks.verify_copilot(tmp_path, ROOT)["state"] == "UNREADABLE"


def test_hook_process_writes_utf8_even_under_cp1252_stdout():
    import os

    env = {**os.environ, "PYTHONIOENCODING": "cp1252"}
    payload = _payload("fix the failing unit test bug in parser \U0001f680")
    done = subprocess.run([sys.executable, str(SCRIPT)], input=json.dumps(payload).encode("utf-8"),
                          capture_output=True, env=env)
    assert done.returncode == 0
    out = json.loads(done.stdout.decode("utf-8"))
    assert "\U0001f680" in out["modifiedTransformedPrompt"]


def test_copilot_config_quotes_powershell_paths_with_spaces_and_apostrophes(tmp_path):
    from governance_tools import model_select_hooks as hooks

    fw = tmp_path / "O'Reilly dir"
    script = fw / hooks.COPILOT_HOOK_SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("# stub\n", encoding="utf-8")
    repo = tmp_path / "consumer"
    repo.mkdir()
    entry = hooks.copilot_config(repo, fw)["hooks"]["userPromptTransformed"][0]
    assert "O''Reilly dir" in entry["powershell"]
    assert entry["powershell"].startswith("python '") and entry["powershell"].endswith("'")
