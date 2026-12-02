"""Copilot dispatch gate: Model Select enforced at the native `task` entry.

Live basis (Copilot CLI 1.0.105, SSDLC isolated clone, S49): with folder trust a
repository preToolUse hook whose entry has ``matcher: "task"`` ran only for the
``task`` tool (view/powershell: 0 ms), and its deny stopped the subagent before
``subagent.started``. Without trust no repository hook ran at all.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import hook_installer
from runtime_hooks.adapters.copilot import dispatch_gate

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "runtime_hooks" / "adapters" / "copilot" / "dispatch_gate.py"
TEMPLATE = ROOT / "governance" / "copilot-hooks-dispatch-gate-template.json"


def run_gate(stdin: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(GATE)], input=stdin, text=True,
                          capture_output=True, timeout=60, check=False)


def test_native_task_dispatch_is_denied_with_the_dispatcher_named():
    payload = {"sessionId": "s", "cwd": "c", "timestamp": 1, "toolName": "task",
               "toolArgs": {"agent_type": "explore", "prompt": "read"}}
    done = run_gate(json.dumps(payload))
    decision = json.loads(done.stdout)
    assert done.returncode == 0 and decision["permissionDecision"] == "deny"
    reason = decision["permissionDecisionReason"]
    assert "governance_tools.model_select_dispatch" in reason
    assert "ask the operator to approve an execution route" in reason
    assert "within your existing authorization" in reason
    assert "grants no tool, data-access, workspace-write or isolation authorization" in reason


@pytest.mark.parametrize("tool", ["view", "powershell", "grep"])
def test_other_tools_are_left_to_copilot(tool):
    done = run_gate(json.dumps({"toolName": tool, "toolArgs": {}}))
    assert done.returncode == 0 and done.stdout == ""


@pytest.mark.parametrize("stdin", ["", "{truncated", "[]", '{"toolArgs": {}}', '{"toolName": 3}'])
def test_unidentifiable_call_fails_closed(stdin):
    assert dispatch_gate.decide(stdin)["permissionDecision"] == "deny"


def test_snake_case_payload_is_recognized():
    assert dispatch_gate.decide('{"tool_name": "task"}')["permissionDecision"] == "deny"
    assert dispatch_gate.decide('{"tool_name": "view"}') is None


def test_template_limits_the_gate_to_the_task_tool():
    config = json.loads(TEMPLATE.read_text(encoding="utf-8"))
    assert config["version"] == 1 and list(config["hooks"]) == ["preToolUse"]
    (entry,) = config["hooks"]["preToolUse"]
    assert entry == {"type": "command", "matcher": "task",
                     "command": "python .github/hooks/ai-governance-dispatch-gate.py", "timeoutSec": 10}


def test_gate_is_a_managed_lifecycle_file_with_its_marker():
    files = {target.as_posix(): (source, marker) for source, target, marker in hook_installer.COPILOT_LIFECYCLE_FILES}
    source, marker = files[".github/hooks/ai-governance-dispatch-gate.py"]
    assert marker in (ROOT / source).read_text(encoding="utf-8")
    source, marker = files[".github/hooks/ai-governance-dispatch-gate.json"]
    assert marker in (ROOT / source).read_text(encoding="utf-8")
    # The session-lifecycle config keeps exactly its managed events.
    lifecycle = json.loads((ROOT / hook_installer.COPILOT_CLI_HOOK_TEMPLATE_REL).read_text(encoding="utf-8"))
    assert "preToolUse" not in lifecycle["hooks"]


def test_installer_deploys_gate_and_records_it_in_the_manifest(tmp_path):
    repo = tmp_path / "consumer"
    (repo / ".git").mkdir(parents=True)
    installed, changed, backups, errors = [], [], [], []
    hook_installer._apply_copilot_lifecycle_files(repo, ROOT, installed=installed, changed=changed,
                                                  backups=backups, errors=errors)
    assert errors == []
    gate = repo / ".github/hooks/ai-governance-dispatch-gate.py"
    config = repo / ".github/hooks/ai-governance-dispatch-gate.json"
    assert gate.read_bytes() == GATE.read_bytes() and config.read_bytes() == TEMPLATE.read_bytes()
    manifest = json.loads((repo / hook_installer.MANAGED_MANIFEST_REL).read_text(encoding="utf-8"))
    assert {".github/hooks/ai-governance-dispatch-gate.py", ".github/hooks/ai-governance-dispatch-gate.json"} <= set(
        manifest.get("files", manifest))


@pytest.mark.parametrize("tool", ["Task", "TASK", " task "])
def test_task_tool_name_is_matched_case_insensitively(tool):
    assert dispatch_gate.decide(json.dumps({"toolName": tool}))["permissionDecision"] == "deny"
