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


def test_no_signal_prompt_leaves_the_prompt_unchanged():
    assert hint.transform(_payload("ok")) == {}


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
