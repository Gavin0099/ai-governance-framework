"""Model Select routing hint: Claude UserPromptSubmit hook and its installer.

Behavior source: the D11 consumer runs (2026-12-02). With only the entry-file
rule an Opus session fixed a T2 bug itself; with per-prompt route context it
delegated to a ``sonnet`` subagent. The hint must never block a prompt.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from governance_tools import model_select_hooks as hooks
from runtime_hooks.adapters.claude_code import model_route_hint as hint

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "runtime_hooks/adapters/claude_code/model_route_hint.py"


def run_hook(stdin: bytes) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", str(SCRIPT)], input=stdin, capture_output=True, timeout=30)


def test_model_work_routes_to_the_registered_claude_profile_and_says_delegate():
    text = hint.route_hint("fix the failing validator test")
    assert "T2 -> `sonnet`" in text and "Agent tool and model `sonnet`" in text
    assert "also when your session model is stronger" in text


def test_security_review_routes_to_opus_and_t0_runs_without_a_model():
    assert "T3 -> `opus`" in hint.route_hint("security review of the boundary validator")
    t0 = hint.route_hint("run the tests")
    assert t0.startswith("[Model Select] This request routes to T0") and "no" not in t0.split("T0")[0]
    assert "do not use a model or a subagent" in t0


def test_hook_process_emits_additional_context_for_user_prompt_submit():
    done = run_hook(json.dumps({"prompt": "修正驗證器的錯誤", "hook_event_name": "UserPromptSubmit"}).encode())
    assert done.returncode == 0
    out = json.loads(done.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "UserPromptSubmit" and "[Model Select]" in out["additionalContext"]


@pytest.mark.parametrize("prompt", ["修正驗證器的錯誤", None, 12])
def test_native_evidence_keeps_claude_route_stdout_byte_identical(tmp_path, prompt):
    (tmp_path / "CLAUDE.md").write_text("Native entry instructions", encoding="utf-8")
    (tmp_path / "governance").mkdir()
    (tmp_path / "governance/AGENT.md").write_text("---\ndefault_load: always\n---\nRules", encoding="utf-8")
    stdin = json.dumps({
        "prompt": prompt, "hook_event_name": "UserPromptSubmit", "session_id": "claude-session",
    }).encode("utf-8")
    env = {key: value for key, value in os.environ.items() if key not in {
        "CLAUDE_PROJECT_DIR", "AI_GOVERNANCE_CONTRACT",
    }}
    args = [sys.executable, "-B", str(SCRIPT)]
    before = subprocess.run(args, input=stdin, env=env, capture_output=True, check=True, timeout=30)
    after = subprocess.run(args, input=stdin, env={**env, "CLAUDE_PROJECT_DIR": str(tmp_path)},
                           capture_output=True, check=True, timeout=30)
    assert before.stdout == after.stdout
    assert before.stderr == after.stderr == b""
    filename = hashlib.sha256(b"claude-session").hexdigest()[:32] + ".jsonl"
    record = json.loads((tmp_path / "artifacts/runtime/level-floor" / filename).read_bytes())
    evidence = record["context_evidence"]
    assert evidence["provider"] == "claude_code"
    assert record["turn_id_sha256"] is None
    if isinstance(prompt, str):
        assert evidence["level"] == "L1" and evidence["selected"] == ["governance/AGENT.md"]
        assert evidence["rendered"] == ["CLAUDE.md", "hook:claude_code:model_route_hint"]
    else:
        assert evidence["level"] == evidence["selected"] == "UNKNOWN"
        assert evidence["rendered"] == ["CLAUDE.md"]


def test_hook_never_blocks_on_bad_input():
    for stdin in (b"", b"not json", b"[]", json.dumps({"prompt": "   "}).encode(), b"\xff\xfe"):
        done = run_hook(stdin)
        assert done.returncode == 0 and done.stdout == b"", stdin


def test_install_uses_project_relative_command_and_preserves_other_hooks(tmp_path):
    repo = tmp_path / "consumer"
    framework = repo / "ai-governance-framework"
    (framework / hooks.HOOK_SCRIPT).parent.mkdir(parents=True)
    (framework / hooks.HOOK_SCRIPT).write_text("", encoding="utf-8")
    settings = repo / ".claude/settings.json"
    other = {"type": "command", "command": "python other.py"}
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"permissions": {"allow": ["Read"]},
                                    "hooks": {"UserPromptSubmit": [{"hooks": [other]}],
                                              "SessionStart": [{"hooks": [other]}]}}), encoding="utf-8")
    assert hooks.verify(repo, framework)["state"] == "NOT_INSTALLED"
    assert hooks.install(repo, framework)["status"] == "installed"
    data = json.loads(settings.read_text(encoding="utf-8"))
    commands = [h["command"] for g in data["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
    assert commands == ["python other.py",
                        'python "$CLAUDE_PROJECT_DIR"/ai-governance-framework/runtime_hooks/adapters/claude_code/model_route_hint.py']
    assert data["permissions"] == {"allow": ["Read"]} and data["hooks"]["SessionStart"] == [{"hooks": [other]}]
    assert hooks.verify(repo, framework)["installed"] is True
    assert hooks.install(repo, framework)["status"] == "already_installed"


def test_install_replaces_a_stale_binding_once(tmp_path):
    repo = tmp_path / "consumer"
    framework = repo / "fw"
    (framework / hooks.HOOK_SCRIPT).parent.mkdir(parents=True)
    (framework / hooks.HOOK_SCRIPT).write_text("", encoding="utf-8")
    stale = {"type": "command", "command": "python E:/elsewhere/" + hooks.HOOK_SCRIPT.as_posix()}
    settings = repo / ".claude/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [stale]}]}}), encoding="utf-8")
    assert hooks.verify(repo, framework)["state"] == "STALE_OR_DUPLICATE"
    hooks.install(repo, framework)
    groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]
    assert len(groups) == 1 and "elsewhere" not in groups[0]["hooks"][0]["command"]


def test_install_refuses_malformed_settings_without_writing(tmp_path):
    repo = tmp_path / "consumer"
    framework = repo / "fw"
    (framework / hooks.HOOK_SCRIPT).parent.mkdir(parents=True)
    (framework / hooks.HOOK_SCRIPT).write_text("", encoding="utf-8")
    settings = repo / ".claude/settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"hooks": {"UserPromptSubmit": {}}}', encoding="utf-8")
    assert hooks.install(repo, framework)["status"] == "blocked"
    assert settings.read_text(encoding="utf-8") == '{"hooks": {"UserPromptSubmit": {}}}'


def test_dispatch_runs_as_a_plain_script_without_pythonpath(tmp_path):
    done = subprocess.run([sys.executable, "-B", str(ROOT / "governance_tools/model_select_dispatch.py"),
                           "--dry-run", "--platform", "antigravity", "--task", "fix the bug"],
                          cwd=tmp_path, capture_output=True, text=True, timeout=30,
                          env={k: v for k, v in __import__("os").environ.items() if k != "PYTHONPATH"})
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["final_profile"] == "gemini-4-hydrogen-medium"


def test_unrecognized_follow_up_prompts_get_no_hint():
    for prompt in ("ok", "continue", "好"):
        assert hint.route_hint(prompt) is None, prompt


def test_baseline_hash_for_agents_base_is_lf_canonical():
    # Review finding (D12): a CRLF working-tree hash would fail on LF checkouts.
    from governance_tools.protected_file_hash import canonical_lf_bytes
    import hashlib, re
    digest = hashlib.sha256(canonical_lf_bytes((ROOT / "AGENTS.base.md").read_bytes())).hexdigest()
    baseline = (ROOT / ".governance/baseline.yaml").read_text(encoding="utf-8")
    assert re.search(r"sha256\.AGENTS\.base\.md: ([0-9a-f]{64})", baseline).group(1) == digest
