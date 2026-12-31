"""Claude Code lifecycle and recovery hook installation, with no Stop closeout.

Claude Code's Stop fires after every response, not at session end (a real
session here ran the old Stop closeout 44 times). The installer manages
SessionStart and SessionEnd for lifecycle, plus PreToolUse and a supported
post-tool event for compact recovery. It removes any legacy governance Stop hook. The safety properties of
the previous installer are kept: unreadable settings are never rewritten,
installation is idempotent, user hooks are preserved, and a governance hook in
another settings scope blocks installation.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from governance_tools import adopt_governance, hook_host_probe, manage_agent_closeout
from governance_tools.copilot_instructions_projection import extract_projection_region
from governance_tools.manage_agent_closeout import ClaudeAdapter

FRAMEWORK = Path(__file__).resolve().parents[1]
LEGACY_V1 = ("python -c " + "'# governance:claude-closeout-v1\nimport sys\n'")
LEGACY_SHELL = "python E:/external/governance_tools/session_closeout_entry.py --project-root . 2>/dev/null || true"


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return ClaudeAdapter()


def write_hook(repo, command, name="settings.json", event="Stop"):
    path = repo / ".claude" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"permissions": {"allow": []}, "hooks": {
        event: [{"hooks": [{"type": "command", "command": command}]}]}}))
    return path


def governance_hooks(data, event):
    return [hook for group in data.get("hooks", {}).get(event, [])
            for hook in group.get("hooks", []) if ClaudeAdapter._is_governance_hook(hook)]


@pytest.mark.parametrize("prior_install", [False, True])
def test_claude_2155_installs_and_verifies_post_tool_use(adapter, tmp_path, monkeypatch, capsys, prior_install):
    repo, framework = consumer_layout(tmp_path)
    settings = repo / ".claude/settings.json"
    if prior_install:
        monkeypatch.setattr(hook_host_probe, "probe_host",
                            lambda platform: {"version": "2.1.335", "events": None})
        assert adapter.install(repo, framework)["status"] == "installed"
        assert "PostToolBatch" in json.loads(settings.read_bytes())["hooks"]

    monkeypatch.setattr(hook_host_probe, "probe_host",
                        lambda platform: {"version": "2.1.55", "events": None})
    monkeypatch.setattr(manage_agent_closeout, "_resolve_framework_root", lambda: framework)

    def cli(operation, exit_code=0):
        monkeypatch.setattr(sys, "argv", [
            "manage_agent_closeout", "--project-root", str(repo), "--format", "json",
            operation, "--agent", "claude",
        ])
        assert manage_agent_closeout.main() == exit_code
        return json.loads(capsys.readouterr().out)

    if prior_install:
        assert not adapter.verify(repo, framework)["installed"]
    result = cli("install")
    assert result["status"] == "installed"
    assert "2.1.55" in result["message"]
    data = json.loads(settings.read_bytes())
    assert set(data["hooks"]) == {"SessionStart", "SessionEnd", "PreToolUse", "PostToolUse"}
    (post,) = governance_hooks(data, "PostToolUse")
    assert post["command"] == adapter._command(repo, framework)
    binding = cli("verify")
    assert binding["installed"]
    assert "PostToolBatch unavailable" in binding["note"]
    assert "native execution is not verified" in binding["note"]
    before = settings.read_bytes()
    assert adapter.install(repo, framework)["status"] == "already_installed"
    assert settings.read_bytes() == before
    del data["hooks"]["PostToolUse"]
    settings.write_text(json.dumps(data), encoding="utf-8")
    assert not cli("verify", exit_code=1)["installed"]


@pytest.mark.parametrize("scope", ["settings.json", "settings.local.json"])
def test_claude_2155_reports_custom_unsupported_batch_without_deleting_it(
    adapter, tmp_path, monkeypatch, scope,
):
    repo, framework = consumer_layout(tmp_path)
    settings = write_hook(repo, "echo user hook", name=scope, event="PostToolBatch")
    before = settings.read_bytes()
    monkeypatch.setattr(hook_host_probe, "probe_host",
                        lambda platform: {"version": "2.1.55", "events": None})
    result = adapter.install(repo, framework)
    assert result["status"] == "blocked"
    assert "PostToolBatch" in result["message"]
    assert settings.read_bytes() == before
    assert not adapter.verify(repo, framework)["installed"]


def test_claude_install_and_verify_respect_detected_event_list(adapter, tmp_path, monkeypatch, capsys):
    repo, framework = consumer_layout(tmp_path)
    monkeypatch.setattr(manage_agent_closeout, "_resolve_framework_root", lambda: framework)
    monkeypatch.setattr(hook_host_probe, "probe_host", lambda platform: {
        "version": "2.1.335", "events": {"SessionStart", "SessionEnd", "PreToolUse", "PostToolUse"},
    })
    for operation in ("install", "verify"):
        monkeypatch.setattr(sys, "argv", [
            "manage_agent_closeout", "--project-root", str(repo), "--format", "json",
            operation, "--agent", "claude",
        ])
        assert manage_agent_closeout.main() == 0
        result = json.loads(capsys.readouterr().out)
        assert "PostToolBatch unavailable" in (result.get("message") or result["note"])
    assert result["installed"]
    settings = repo / ".claude/settings.json"
    assert set(json.loads(settings.read_bytes())["hooks"]) == {
        "SessionStart", "SessionEnd", "PreToolUse", "PostToolUse",
    }


def test_claude_install_blocks_when_no_read_completion_event_is_supported(adapter, tmp_path, monkeypatch):
    repo, framework = consumer_layout(tmp_path)
    monkeypatch.setattr(hook_host_probe, "probe_host", lambda platform: {
        "version": "2.1.335", "events": {"SessionStart", "SessionEnd", "PreToolUse"},
    })
    assert adapter.install(repo, framework)["status"] == "blocked"
    assert not (repo / ".claude/settings.json").exists()
    assert not adapter.verify(repo, framework)["installed"]


@pytest.mark.parametrize("hooks_already_installed", [False, True])
def test_claude_only_install_projects_formal_closeout_guidance(
    adapter, tmp_path, monkeypatch, capsys, hooks_already_installed
):
    repo = tmp_path / "Claude consumer"
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    assert adopt_governance.adopt_existing(repo, FRAMEWORK) == 0
    capsys.readouterr()
    claude = repo / "CLAUDE.md"
    agents = repo / "AGENTS.md"
    assert not claude.exists()
    original_agents = agents.read_text(encoding="utf-8")
    assert "Formal Closeout on Request" not in original_agents

    if hooks_already_installed:
        settings = repo / ".claude/settings.json"
        settings.parent.mkdir()
        hooks = adapter._expected_hooks(repo, FRAMEWORK)
        settings.write_text(json.dumps({"hooks": {
            event: [{"hooks": [hook]}] for event, hook in hooks.items()
        }}), encoding="utf-8")
        claude.write_text("# Consumer Claude instructions\n", encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "manage_agent_closeout", "--project-root", str(repo), "--format", "json",
        "install", "--agent", "claude",
    ])
    assert manage_agent_closeout.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("already_installed" if hooks_already_installed else "installed")
    assert "CLAUDE.md and AGENTS.md" in result["message"]
    assert adapter.verify(repo, FRAMEWORK)["installed"]

    for path in (claude, agents):
        guidance = path.read_text(encoding="utf-8")
        assert guidance.count("Formal Closeout on Request") == 1
        assert "governance_tools/prepare_closeout_candidate.py" in guidance
        assert "governance_tools.claude_formal_closeout --owner-request" in guidance
    assert agents.read_text(encoding="utf-8").startswith(original_agents.rstrip())
    if hooks_already_installed:
        assert claude.read_text(encoding="utf-8").startswith("# Consumer Claude instructions\n")
    assert not (repo / "GEMINI.md").exists()
    assert not (repo / ".github/copilot-instructions.md").exists()
    assert not (repo / ".github/hooks").exists()


def test_claude_install_reuses_starter_pack_checkpoint_projection(adapter, tmp_path):
    target = tmp_path / "CLAUDE.md"
    starter = (FRAMEWORK / "examples/starter-pack/CLAUDE.md").read_bytes()
    target.write_bytes(starter)
    original_projection = extract_projection_region(starter.decode("utf-8"))[:2]

    assert adapter.install(tmp_path, FRAMEWORK)["status"] == "installed"
    installed = target.read_bytes()
    assert extract_projection_region(installed.decode("utf-8"))[:2] == original_projection
    assert installed.startswith(starter)
    assert b"governance_tools.claude_formal_closeout --owner-request" in installed
    assert adapter.install(tmp_path, FRAMEWORK)["status"] == "already_installed"
    assert target.read_bytes() == installed


def test_missing_settings_installs_session_start_and_end_only(adapter, tmp_path):
    path = tmp_path / ".claude/settings.json"
    framework = tmp_path / "framework"
    assert adapter.install(tmp_path, framework)["status"] == "installed"
    data = json.loads(path.read_text(encoding="utf-8"))
    (start,) = governance_hooks(data, "SessionStart")
    (end,) = governance_hooks(data, "SessionEnd")
    assert start["command"] == adapter._command(tmp_path, framework, "session_start")
    assert end["command"] == adapter._command(tmp_path, framework, "session_end")
    assert end["timeout"] == 5
    assert "Stop" not in data["hooks"]
    assert adapter.verify(tmp_path, framework)["installed"] is True


@pytest.mark.parametrize("original", [
    pytest.param({"permissions": {"allow": ["Read"], "deny": ["Bash(private)"]}},
                 id="permissions"),
    pytest.param({"hooks": {
        "Stop": [{"matcher": "", "custom_group_key": {"keep": True}, "hooks": [
            {"type": "command", "command": "echo custom-stop", "timeout": 17},
        ]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "echo custom-start"}]}],
        "PreToolUse": [{"hooks": [{"type": "command", "command": "echo custom-pre"}]}],
    }}, id="custom_hooks"),
    pytest.param({"unknown_key": {"nested": [False, None, {"keep": "unchanged"}]},
                  "env": {"CUSTOM_SETTING": "preserved"}}, id="unknown_top_level"),
])
def test_valid_utf8_settings_preserved_and_install_idempotent(adapter, tmp_path, original):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps(original), encoding="utf-8")
    framework = tmp_path / "framework"

    assert adapter.install(tmp_path, framework)["status"] == "installed"

    data = json.loads(path.read_text(encoding="utf-8"))
    for key, value in original.items():
        if key != "hooks":
            assert data[key] == value
    for event, groups in original.get("hooks", {}).items():
        if event in ("SessionStart", "PreToolUse"):
            assert data["hooks"][event][:-1] == groups  # user hook kept, ours appended
        else:
            assert data["hooks"][event] == groups  # custom Stop untouched
    assert len(governance_hooks(data, "SessionStart")) == 1
    assert len(governance_hooks(data, "SessionEnd")) == 1
    before_retry = path.read_bytes()
    assert adapter.install(tmp_path, framework)["status"] == "already_installed"
    assert path.read_bytes() == before_retry


@pytest.mark.parametrize("payload", [
    pytest.param(b'\xef\xbb\xbf{"permissions":{"deny":["Bash(private)"]}}', id="utf8_bom"),
    pytest.param(b'{"permissions":{"deny":["Bash(private)"]}', id="malformed_json"),
    pytest.param(b'{"unknown_key":"\xff"}', id="invalid_utf8"),
    pytest.param(b'[]', id="non_object_settings"),
    pytest.param(b'{"hooks":[]}', id="non_object_hooks"),
    pytest.param(b'{"hooks":{"Stop":{}}}', id="non_list_stop"),
    pytest.param(b'{"hooks":{"SessionStart":{}}}', id="non_list_session_start"),
    pytest.param(b'{"hooks":{"SessionEnd":[null]}}', id="non_object_session_end_group"),
    pytest.param(b'{"hooks":{"Stop":[{"hooks":{}}]}}', id="non_list_group_hooks"),
])
def test_invalid_existing_settings_blocked_without_writes(adapter, tmp_path, payload):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    path.write_bytes(payload)

    result = adapter.install(tmp_path, tmp_path / "framework")

    assert (result["status"], path.read_bytes()) == ("blocked", payload)
    assert result["location"] == str(path)
    assert "settings" in result["message"].lower()
    assert "not modified" in result["message"].lower()
    assert list(path.parent.iterdir()) == [path]


def test_settings_read_error_blocked_without_writes(adapter, tmp_path, monkeypatch):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    original = b'{"permissions":{"deny":["Bash(private)"]}}'
    path.write_bytes(original)
    read_text = Path.read_text

    def fail_target_read(candidate, *args, **kwargs):
        if candidate == path:
            raise PermissionError("settings read denied")
        return read_text(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_target_read)
    result = adapter.install(tmp_path, tmp_path / "framework")

    assert result["status"] == "blocked"
    assert "settings read denied" in result["message"]
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_settings_parser_recursion_error_blocked_without_writes(adapter, tmp_path, monkeypatch):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    original = b'{"permissions":{"deny":["Bash(private)"]}}'
    path.write_bytes(original)

    def parser_failure(_content):
        raise RecursionError("settings nesting exceeds parser limit")

    with monkeypatch.context() as patch:
        patch.setattr(json, "loads", parser_failure)
        result = adapter.install(tmp_path, tmp_path / "framework")

    assert result["status"] == "blocked"
    assert result["location"] == str(path)
    assert "not modified" in result["message"].lower()
    assert "parser limit" in result["message"]
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_nested_settings_install_succeeds_and_preserves_strings(adapter, tmp_path):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    value = {"text": '[{' * 200 + '\\"}]'}
    for _ in range(126):
        value = [value]
    original = {"unknown_key": value}
    path.write_text(json.dumps(original), encoding="utf-8")

    assert adapter.install(tmp_path, tmp_path / "framework")["status"] == "installed"
    assert json.loads(path.read_text(encoding="utf-8"))["unknown_key"] == value


@pytest.mark.parametrize("array_depth", [128, 200, 5000])
def test_deep_settings_cli_returns_structured_failure_without_writes(tmp_path, array_depth):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    original = b'{"unknown_key":' + b'[' * array_depth + b'0' + b']' * array_depth + b'}'
    path.write_bytes(original)

    result = subprocess.run([
        sys.executable, "-B", "-m", "governance_tools.manage_agent_closeout",
        "--project-root", str(tmp_path), "--format", "json", "install", "--agent", "claude",
    ], cwd=FRAMEWORK, capture_output=True, text=True, timeout=30)

    assert result.returncode == 1
    assert result.stdout, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "blocked"
    assert payload["location"] == str(path)
    assert "not modified" in payload["message"].lower()
    assert "nesting exceeds 128 levels" in payload["message"]
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("agent", ["claude", "gemini"])
@pytest.mark.parametrize("operation", ["install", "verify", "uninstall"])
@pytest.mark.parametrize("payload", [b'{invalid', b'{"value":' + b'[' * 128 + b'0' + b']' * 128 + b'}'], ids=["malformed", "deep"])
def test_unsafe_project_settings_cli_contract_and_no_writes(tmp_path, monkeypatch, capsys, agent, operation, payload):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    repo = tmp_path / "repo"
    path = repo / f".{agent}/settings.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    monkeypatch.setattr(sys, "argv", ["manage_agent_closeout", "--project-root", str(repo),
                                    "--format", "json", operation, "--agent", agent])

    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked"
    assert result["location"] == str(path)
    if operation == "verify":
        assert result["installed"] is False
        assert result["manual_only"] is False
        assert result["binding_state"] == "STALE_OR_WRONG_BINDING"
        assert result["closeout_readiness"] == manage_agent_closeout.closeout_execution_readiness(repo, FRAMEWORK)
    assert path.read_bytes() == payload
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [path]


@pytest.mark.parametrize("scope", ["project", "local", "user"])
@pytest.mark.parametrize("payload", [b'{invalid', b'{"value":' + b'[' * 128 + b'0' + b']' * 128 + b'}'], ids=["malformed", "deep"])
def test_claude_verify_reports_unsafe_settings_scope(adapter, tmp_path, scope, payload):
    paths = {"project": tmp_path / ".claude/settings.json",
             "local": tmp_path / ".claude/settings.local.json",
             "user": tmp_path / "home/.claude/settings.json"}
    path = paths[scope]
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    result = adapter.verify(tmp_path, FRAMEWORK)
    assert result["status"] == "blocked"
    assert result["location"] == str(path)
    assert result["binding_state"] == "STALE_OR_WRONG_BINDING"
    assert result["closeout_readiness"] == manage_agent_closeout.closeout_execution_readiness(tmp_path, FRAMEWORK)
    assert path.read_bytes() == payload


@pytest.mark.parametrize("agent,relative_path", [("claude", ".claude/settings.json"),
    ("gemini", ".gemini/settings.json"), ("codex", ".codex/hooks.json"),
    ("copilot", ".github/hooks/session-end.json")])
@pytest.mark.parametrize("payload", [b'{invalid', b'{"value":' + b'[' * 128 + b'0' + b']' * 128 + b'}'], ids=["malformed", "deep"])
def test_all_install_preflights_each_adapter_before_writes(tmp_path, monkeypatch, capsys, agent, relative_path, payload):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    repo = tmp_path / "repo"
    path = repo / relative_path
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    monkeypatch.setattr(sys, "argv", ["manage_agent_closeout", "--project-root", str(repo),
                                    "--format", "json", "install", "--agent", "all"])
    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert (result["agent"], result["status"], result["location"]) == (agent, "blocked", str(path))
    assert path.read_bytes() == payload
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == [path]


@pytest.mark.parametrize("payload", [b'[' * 200 + b'0' + b']' * 200, b'{invalid'])
def test_unsafe_local_settings_block_install_and_verify_without_writes(tmp_path, monkeypatch, capsys, payload):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    path = tmp_path / ".claude/settings.local.json"
    path.parent.mkdir()
    path.write_bytes(payload)
    monkeypatch.setattr(sys, "argv", [
        "manage_agent_closeout", "--project-root", str(tmp_path), "--format", "json",
        "install", "--agent", "claude",
    ])

    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked"
    assert result["location"] == str(path)
    assert path.read_bytes() == payload
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()) == [
        ".claude/settings.local.json"]
    assert ClaudeAdapter().verify(tmp_path, FRAMEWORK)["status"] == "blocked"


def test_all_install_preflights_gemini_before_any_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    path = tmp_path / ".gemini/settings.json"
    path.parent.mkdir()
    original = b'{"value":' + b'[' * 200 + b'0' + b']' * 200 + b'}'
    path.write_bytes(original)
    monkeypatch.setattr(sys, "argv", [
        "manage_agent_closeout", "--project-root", str(tmp_path), "--format", "json",
        "install", "--agent", "all",
    ])

    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "blocked"
    assert result["agent"] == "gemini"
    assert result["location"] == str(path)
    assert "nesting exceeds 128 levels" in result["message"]
    assert path.read_bytes() == original
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()) == [
        ".gemini/settings.json"]
    assert manage_agent_closeout.GeminiAdapter().verify(tmp_path, FRAMEWORK)["status"] == "blocked"


def test_all_install_copilot_disabled_blocks_all_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    path = tmp_path / ".github/hooks/session-end.json"
    path.parent.mkdir(parents=True)
    original = b'{"disableAllHooks": true}'
    path.write_bytes(original)
    monkeypatch.setattr(sys, "argv", ["manage_agent_closeout", "--project-root", str(tmp_path),
                                    "--format", "json", "install", "--agent", "all"])
    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["agent"] == "copilot"
    assert result["status"] in {"blocked", "error"}
    assert path.read_bytes() == original
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()] == [
        ".github/hooks/session-end.json"]


def test_all_install_gemini_conflict_blocks_all_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    path = tmp_path / "home/.gemini/settings.json"
    path.parent.mkdir(parents=True)
    original = json.dumps({"hooks": {"SessionEnd": [{"hooks": [
        {"type": "command", "command": LEGACY_SHELL}]}]}}).encode()
    path.write_bytes(original)
    monkeypatch.setattr(sys, "argv", ["manage_agent_closeout", "--project-root", str(tmp_path),
                                    "--format", "json", "install", "--agent", "all"])
    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["agent"] == "gemini" and result["status"] == "blocked"
    assert path.read_bytes() == original
    assert [p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()] == [
        "home/.gemini/settings.json"]


def test_all_install_invalid_gemini_instructions_blocks_all_writes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.delenv("GEMINI_CLI_HOME", raising=False)
    path = tmp_path / "GEMINI.md"
    path.write_bytes(b"\xff")
    monkeypatch.setattr(sys, "argv", ["manage_agent_closeout", "--project-root", str(tmp_path),
                                    "--format", "json", "install", "--agent", "all"])
    assert manage_agent_closeout.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["agent"] == "gemini" and result["status"] == "blocked"
    assert path.read_bytes() == b"\xff"
    assert [p.name for p in tmp_path.iterdir()] == ["GEMINI.md"]


@pytest.mark.parametrize("payload", [b'{"value":' + b'[' * 128 + b'0' + b']' * 128 + b'}', b'{invalid'])
def test_uninstall_unsafe_settings_blocks_without_writes(adapter, tmp_path, payload):
    path = tmp_path / ".claude/settings.json"
    path.parent.mkdir()
    path.write_bytes(payload)
    result = adapter.uninstall(tmp_path)
    assert result["status"] == "blocked"
    assert result["location"] == str(path)
    assert path.read_bytes() == payload


def test_correct_binding_is_idempotent(adapter, tmp_path):
    assert adapter.install(tmp_path, tmp_path / "fw")["status"] == "installed"
    path = tmp_path / ".claude/settings.json"
    before = path.read_bytes()
    assert adapter.verify(tmp_path, tmp_path / "fw")["binding_state"] == "CORRECTLY_INSTALLED"
    assert adapter.install(tmp_path, tmp_path / "fw")["status"] == "already_installed"
    assert path.read_bytes() == before


@pytest.mark.parametrize("legacy", [LEGACY_SHELL, LEGACY_V1], ids=["shell_or_true", "closeout_v1"])
def test_legacy_stop_closeout_is_reported_stale_and_replaced(adapter, tmp_path, legacy):
    path = write_hook(tmp_path, legacy)
    assert adapter.verify(tmp_path, tmp_path / "fw")["binding_state"] == "STALE_OR_WRONG_BINDING"
    result = adapter.install(tmp_path, tmp_path / "fw")
    assert result["status"] == "installed" and "replaced" in result["message"]
    data = json.loads(path.read_text())
    assert "Stop" not in data["hooks"]  # the governance-only group and event are gone
    assert len(governance_hooks(data, "SessionStart")) == 1
    assert len(governance_hooks(data, "SessionEnd")) == 1
    assert data["permissions"] == {"allow": []}
    assert adapter.verify(tmp_path, tmp_path / "fw")["installed"] is True


def test_wrong_framework_binding_is_replaced_without_duplication(adapter, tmp_path):
    path = write_hook(tmp_path, adapter._command(tmp_path, tmp_path / "old-fw", "session_start"),
                      event="SessionStart")
    assert adapter.verify(tmp_path, tmp_path / "fw")["binding_state"] == "STALE_OR_WRONG_BINDING"
    assert adapter.install(tmp_path, tmp_path / "fw")["status"] == "installed"
    data = json.loads(path.read_text())
    (start,) = governance_hooks(data, "SessionStart")
    assert start["command"] == adapter._command(tmp_path, tmp_path / "fw", "session_start")


def test_wrong_session_end_timeout_is_stale(adapter, tmp_path):
    assert adapter.install(tmp_path, tmp_path / "fw")["status"] == "installed"
    path = tmp_path / ".claude/settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["SessionEnd"][0]["hooks"][0]["timeout"] = 60
    path.write_text(json.dumps(data))
    assert adapter.verify(tmp_path, tmp_path / "fw")["binding_state"] == "STALE_OR_WRONG_BINDING"


def test_similar_text_is_neither_current_nor_deleted(adapter, tmp_path):
    text = "echo session_closeout_entry session_lifecycle.py"
    path = write_hook(tmp_path, text)
    assert adapter.verify(tmp_path, tmp_path)["binding_state"] == "NOT_INSTALLED"
    adapter.install(tmp_path, tmp_path)
    assert json.loads(path.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"] == text


@pytest.mark.parametrize("event", ["Stop", "SessionStart", "SessionEnd"])
def test_override_conflict_does_not_create_second_hook(adapter, tmp_path, event):
    command = LEGACY_SHELL if event == "Stop" else adapter._command(tmp_path, tmp_path / "other", "session_start")
    path = write_hook(tmp_path, command, "settings.local.json", event=event)
    before = path.read_bytes()
    assert adapter.install(tmp_path, tmp_path)["status"] == "blocked"
    assert path.read_bytes() == before
    assert not (tmp_path / ".claude/settings.json").exists()


def consumer_layout(tmp_path, *, markers=True, registration=True, relative="fw"):
    """A consumer layout, with the two stable preconditions independently removable."""
    consumer = tmp_path / "consumer"
    framework = consumer / relative
    framework.mkdir(parents=True)
    if markers:
        (consumer / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
        (consumer / "governance").mkdir()
    if registration:
        (consumer / ".gitmodules").write_text(
            '[submodule "framework"]\n\tpath = ' + relative + "\n\turl = ../framework\n",
            encoding="utf-8")
    return consumer, framework


def test_install_reports_a_layout_that_cannot_run_the_declared_command(adapter, tmp_path):
    """install declares a save-progress command; the layout that rejects it is reported (#257)."""
    consumer, framework = consumer_layout(tmp_path, markers=False, registration=False)
    result = adapter.install(consumer, framework)
    assert result["status"] == "installed"
    readiness = result["closeout_readiness"]
    assert readiness["ready"] is False and readiness["undetermined"] == []
    reasons = " ".join(readiness["unmet"])
    assert "ROOT_BINDING_WOULD_FAIL" in reasons and "AGENTS.md" in reasons
    assert "FRAMEWORK_NOT_REGISTERED_SUBMODULE" in reasons
    assert "cannot be shown to run in this layout" in result["message"]
    assert adapter.verify(consumer, framework)["closeout_readiness"] == readiness


@pytest.mark.parametrize("missing", ["markers", "registration"])
def test_each_precondition_is_reported_on_its_own(adapter, tmp_path, missing):
    consumer, framework = consumer_layout(
        tmp_path, markers=missing != "markers", registration=missing != "registration")
    readiness = adapter.install(consumer, framework)["closeout_readiness"]
    expected = ("ROOT_BINDING_WOULD_FAIL" if missing == "markers"
                else "FRAMEWORK_NOT_REGISTERED_SUBMODULE")
    assert [reason.split(":")[0] for reason in readiness["unmet"]] == [expected]


def test_a_ready_layout_is_reported_without_a_caveat(adapter, tmp_path):
    consumer, framework = consumer_layout(tmp_path)
    result = adapter.install(consumer, framework)
    assert result["closeout_readiness"] == {
        "ready": True, "unmet": [], "undetermined": [],
        "declared_entry": "governance_tools/prepare_closeout_candidate.py"}
    assert "cannot be shown to run" not in result["message"]
    assert adapter.verify(consumer, framework)["note"] == (
        "Configuration binding only; native execution is not verified.")


@pytest.mark.parametrize("working_dir", [".", "subdir/nested", "outside"])
def test_project_local_claude_commands_run_after_worktree_move(adapter, tmp_path, monkeypatch, working_dir):
    consumer, framework = consumer_layout(tmp_path, relative="ai-governance-framework")
    (consumer / ".git").mkdir()
    (consumer / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    for script in (adapter.LIFECYCLE_SCRIPT, adapter.RECOVERY_SCRIPT):
        target = framework / script
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "print(json.dumps([Path(__file__).resolve().as_posix(), *sys.argv[1:]]))\n",
            encoding="utf-8",
        )
    assert adapter.install(consumer, framework)["status"] == "installed"
    config = consumer / ".claude/settings.json"
    installed = config.read_bytes()
    for event in ("SessionStart", "SessionEnd", "PreToolUse", "PostToolBatch"):
        [[hook]] = [group["hooks"] for group in json.loads(installed)["hooks"][event]]
        assert consumer.as_posix() not in hook["command"]
        assert "args" not in hook

    moved = consumer.rename(tmp_path / "other worktree")
    assert adapter.verify(moved, moved / framework.name)["installed"]
    assert adapter.install(moved, moved / framework.name)["status"] == "already_installed"
    assert (moved / ".claude/settings.json").read_bytes() == installed
    if working_dir == "outside":
        cwd = tmp_path / working_dir
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(moved))
    else:
        cwd = moved / working_dir
        monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    cwd.mkdir(parents=True, exist_ok=True)
    shell = ["powershell.exe", "-NoProfile", "-Command"] if os.name == "nt" else ["/bin/sh", "-c"]
    for event, groups in json.loads(installed)["hooks"].items():
        command = groups[0]["hooks"][0]["command"]
        result = subprocess.run([*shell, command], cwd=cwd, capture_output=True, timeout=15)
        assert result.returncode == 0, result.stderr
        script, *args, flag, root = json.loads(result.stdout)
        assert flag == "--project-root"
        assert Path(root) == moved
        if event in adapter.RECOVERY_EVENTS:
            assert script == (moved / framework.name / adapter.RECOVERY_SCRIPT).as_posix()
            assert args == []
        else:
            assert script == (moved / framework.name / adapter.LIFECYCLE_SCRIPT).as_posix()
            assert args == ["--event", {"SessionStart": "session_start", "SessionEnd": "session_end"}[event]]

    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    result = subprocess.run([*shell, command], cwd=outside, capture_output=True, timeout=15)
    assert result.returncode == 1
    assert b"NOT_PERSISTED" in result.stderr
    assert not result.stdout


def test_readiness_accepts_self_hosted_framework(tmp_path):
    from governance_tools import manage_agent_closeout as manage

    root = tmp_path / "framework"
    (root / "governance_tools").mkdir(parents=True)
    (root / "governance").mkdir()
    (root / ".git").mkdir()
    (root / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
    (root / "governance" / "framework.lock.json").write_text(
        json.dumps({"_self_reference_note": "framework checkout"}), encoding="utf-8")
    for name in ("adoption_doctor.py", "hook_install_validator.py", "prepare_closeout_candidate.py"):
        (root / "governance_tools" / name).touch()

    readiness = manage.closeout_execution_readiness(root, root, self_hosted_supported=True)
    assert readiness["ready"] is True, readiness
    assert readiness["unmet"] == [] and readiness["undetermined"] == []
    # Only Claude publication accepts the framework's own root (closeout_handoff
    # _framework_preflight); other agents still need a registered submodule.
    assert [reason.split(":")[0] for reason in
            manage.closeout_execution_readiness(root, root)["unmet"]] == ["FRAMEWORK_NOT_INSIDE_PROJECT"]
    # The Claude publication preflight requires the checkout's Git metadata.
    (root / ".git").rmdir()
    assert manage.closeout_execution_readiness(root, root, self_hosted_supported=True)["ready"] is False
    (root / ".git").mkdir()
    # A consumer that copied the lock and detector files but not the entry is not the framework.
    (root / "governance_tools" / "prepare_closeout_candidate.py").unlink()
    assert manage.closeout_execution_readiness(root, root, self_hosted_supported=True)["ready"] is False


@pytest.mark.parametrize("hooks_already_installed", [False, True])
@pytest.mark.parametrize("missing", [None, "identity", "entry", "git"])
def test_c02_self_hosted_install_preserves_instructions_only_with_full_identity(
    adapter, tmp_path, hooks_already_installed, missing,
):
    root = tmp_path / "framework"
    (root / "governance_tools").mkdir(parents=True)
    (root / "governance").mkdir()
    (root / ".git").mkdir()
    originals = {name: f"# Framework {name}\r\nExisting owner rules.\r\n".encode()
                 for name in ("AGENTS.md", "CLAUDE.md")}
    for name, content in originals.items():
        (root / name).write_bytes(content)
    (root / "governance/framework.lock.json").write_text(
        json.dumps({"_self_reference_note": "framework checkout"}), encoding="utf-8")
    (root / "governance/agent-contract-template.md").write_bytes(
        (FRAMEWORK / "governance/agent-contract-template.md").read_bytes())
    for name in ("adoption_doctor.py", "hook_install_validator.py", "prepare_closeout_candidate.py"):
        (root / "governance_tools" / name).touch()
    if missing == "identity":
        (root / "governance/framework.lock.json").unlink()
    elif missing == "entry":
        (root / "governance_tools/prepare_closeout_candidate.py").unlink()
    elif missing == "git":
        (root / ".git").rmdir()
    if hooks_already_installed:
        settings = root / ".claude/settings.json"
        settings.parent.mkdir()
        settings.write_text(json.dumps({"hooks": {
            event: [{"hooks": [hook]}] for event, hook in adapter._expected_hooks(root, root).items()
        }}), encoding="utf-8")
    result = adapter.install(root, root)
    assert result["status"] == ("already_installed" if hooks_already_installed else "installed")
    assert adapter.verify(root, root)["installed"] is True
    if missing is None:
        assert result["closeout_readiness"]["ready"] is True
        assert {name: (root / name).read_bytes() for name in originals} == originals
        assert not list(root.glob("*.bak*"))
        assert "Formal closeout guidance is in CLAUDE.md and AGENTS.md." not in result["message"]
        # A second install is still read-only on tracked instructions.
        assert adapter.install(root, root)["status"] == "already_installed"
        assert {name: (root / name).read_bytes() for name in originals} == originals
    else:
        assert result["closeout_readiness"]["ready"] is False
        for name in originals:
            assert b"Formal Closeout on Request" in (root / name).read_bytes()
        assert "Formal closeout guidance is in CLAUDE.md and AGENTS.md." in result["message"]


def test_readiness_rejects_same_path_without_self_hosted_identity(tmp_path):
    from governance_tools import manage_agent_closeout as manage

    (tmp_path / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
    (tmp_path / "governance").mkdir()
    (tmp_path / "governance_tools").mkdir()
    (tmp_path / "governance_tools" / "prepare_closeout_candidate.py").touch()
    (tmp_path / ".git").mkdir()
    readiness = manage.closeout_execution_readiness(tmp_path, tmp_path, self_hosted_supported=True)
    assert [reason.split(":")[0] for reason in readiness["unmet"]] == [
        "FRAMEWORK_NOT_INSIDE_PROJECT"]


def test_framework_outside_the_project_is_reported_not_merely_installed(adapter, tmp_path):
    """The external-absolute-path install: status installed, no success path (#257)."""
    consumer, _ = consumer_layout(tmp_path)
    outside = tmp_path / "outside-framework"
    outside.mkdir()
    result = adapter.install(consumer, outside)
    assert result["status"] == "installed"
    assert [reason.split(":")[0] for reason in result["closeout_readiness"]["unmet"]] == [
        "FRAMEWORK_NOT_INSIDE_PROJECT"]


def test_readiness_survives_a_missing_runtime_dependency(adapter, tmp_path, monkeypatch):
    """Report-only must stay report-only: no runtime import may block install.

    The root predicate lives in the closeout pipeline, which imports PyYAML
    transitively. On stdlib-only Python that import fails, and install/verify
    must still return a result (#261 review finding).
    """
    import builtins
    from governance_tools import manage_agent_closeout as manage
    consumer, framework = consumer_layout(tmp_path)
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "governance_tools.session_closeout_entry":
            raise ModuleNotFoundError("No module named 'yaml'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    readiness = manage.closeout_execution_readiness(consumer, framework)
    assert readiness["ready"] is False and readiness["unmet"] == []
    assert [reason.split(":")[0] for reason in readiness["undetermined"]] == [
        "ROOT_PREDICATE_UNAVAILABLE"]
    result = adapter.install(consumer, framework)
    assert result["status"] == "installed"
    assert adapter.verify(consumer, framework)["installed"] is True


def test_an_unreadable_layout_is_undetermined_not_unmet(adapter, tmp_path, monkeypatch):
    """A layout that could not be read must never be reported as a failed precondition."""
    from governance_tools import manage_agent_closeout as manage
    consumer, framework = consumer_layout(tmp_path)
    monkeypatch.setattr(manage, "_registered_submodule_paths", lambda _consumer: None)
    readiness = manage.closeout_execution_readiness(consumer, framework)
    assert readiness["ready"] is False and readiness["unmet"] == []
    assert [reason.split(":")[0] for reason in readiness["undetermined"]] == [
        "SUBMODULE_REGISTRATION_UNREADABLE"]


def test_uninstall_removes_lifecycle_and_legacy_hooks_only(adapter, tmp_path):
    path = write_hook(tmp_path, LEGACY_SHELL)
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"] = [{"hooks": [{"type": "command", "command": "echo custom"}]}]
    path.write_text(json.dumps(data))
    assert adapter.install(tmp_path, tmp_path / "fw")["status"] == "installed"
    assert adapter.uninstall(tmp_path)["status"] == "uninstalled"
    after = json.loads(path.read_text())
    assert after["hooks"] == {"PreToolUse": [{"hooks": [{"type": "command", "command": "echo custom"}]}]}
    assert adapter.uninstall(tmp_path)["status"] == "not_found"


# ── the installed commands, executed the way Claude Code runs them ───────────

def _bash():
    bash = "C:/Program Files/Git/bin/bash.exe" if os.name == "nt" else shutil.which("bash")
    if not bash or not Path(bash).exists():
        pytest.skip("Native Bash unavailable")
    return bash


def _git_repo(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    return path.resolve()


def _run_installed(bash, repo, event, payload):
    command = ClaudeAdapter._command(repo, FRAMEWORK, event)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    return subprocess.run([bash, "-c", command], cwd=repo, input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)


def test_installed_commands_start_and_checkpoint_through_bash(tmp_path):
    bash = _bash()
    repo = _git_repo(tmp_path / "repo with spaces")
    base = {"session_id": "a1b2c3d4-0000-4000-8000-000000000001", "cwd": str(repo), "transcript_path": "t"}

    start = _run_installed(bash, repo, "session_start",
                           {**base, "hook_event_name": "SessionStart", "source": "startup"})
    assert start.returncode == 0, start.stderr
    context = json.loads(start.stdout)["hookSpecificOutput"]
    assert context["hookEventName"] == "SessionStart"
    assert "identity=root_bound" in context["additionalContext"]

    end = _run_installed(bash, repo, "session_end",
                         {**base, "hook_event_name": "SessionEnd", "reason": "prompt_input_exit"})
    assert end.returncode == 0, end.stderr
    assert not end.stdout  # SessionEnd output is discarded by Claude Code anyway
    checkpoint = repo / f"artifacts/runtime/session-checkpoints/{base['session_id']}.json"
    assert json.loads(checkpoint.read_text())["trigger_mode"] == "native_hook"
    assert not (repo / "artifacts/runtime/closeout-completions").exists()


def test_installed_command_failure_is_visible_and_never_exit_2(tmp_path):
    bash = _bash()
    repo = _git_repo(tmp_path / "repo")
    other = _git_repo(tmp_path / "other")
    result = _run_installed(bash, repo, "session_start", {
        "session_id": "a1b2c3d4-0000-4000-8000-000000000002", "cwd": str(other),
        "hook_event_name": "SessionStart", "source": "startup", "transcript_path": "t"})
    assert result.returncode == 1
    assert "do not match" in result.stderr
    assert not result.stdout
    assert not (repo / "artifacts").exists() and not (other / "artifacts").exists()


def test_only_the_claude_adapter_reports_the_self_hosted_checkout_ready(tmp_path):
    from governance_tools import manage_agent_closeout as manage

    root = tmp_path / "framework"
    (root / "governance_tools").mkdir(parents=True)
    (root / "governance").mkdir()
    (root / ".git").mkdir()
    (root / "AGENTS.md").write_text("fixture\n", encoding="utf-8")
    (root / "governance" / "framework.lock.json").write_text(
        json.dumps({"_self_reference_note": "framework checkout"}), encoding="utf-8")
    for name in ("adoption_doctor.py", "hook_install_validator.py", "prepare_closeout_candidate.py"):
        (root / "governance_tools" / name).touch()

    assert manage.ClaudeAdapter().verify(root, root)["closeout_readiness"]["ready"] is True
    gemini = manage.GeminiAdapter().verify(root, root)
    assert gemini["closeout_readiness"]["ready"] is False, gemini
