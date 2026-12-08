"""Exercise the real pre-validation Git discovery child and its controls."""

import os
import subprocess
from pathlib import Path

import pytest

from runtime_hooks.adapters.copilot import lifecycle
from tests.test_prepare_closeout_candidate import VSCODE_COPILOT_GIT_ENV


@pytest.fixture
def repositories(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)
    consumer, other = tmp_path / "consumer", tmp_path / "other"
    for repo in (consumer, other):
        subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    monkeypatch.setenv("AI_GOVERNANCE_FRAMEWORK_ROOT", str(Path(__file__).resolve().parents[1]))
    return consumer, other


def _snapshot(root):
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _marker_command(tmp_path):
    marker = tmp_path / "fsmonitor-marker"
    script = tmp_path / "fsmonitor.sh"
    script.write_text(f"#!/bin/sh\necho invoked > '{marker.as_posix()}'\n", encoding="utf-8")
    return marker, f"sh '{script.as_posix()}'"


@pytest.mark.parametrize("event", ["session_start", "session_end"])
@pytest.mark.parametrize("override", ["git_dir", "ceiling", "config"])
def test_unsupported_host_environment_only_starts_isolated_bootstrap(
    repositories, tmp_path, monkeypatch, event, override,
):
    consumer, other = repositories
    marker, command = _marker_command(tmp_path)
    settings = {
        "git_dir": {"GIT_DIR": str(other / ".git")},
        "ceiling": {"GIT_CEILING_DIRECTORIES": str(tmp_path)},
        "config": {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor",
                   "GIT_CONFIG_VALUE_0": command},
    }
    before = _snapshot(consumer)
    for key, value in settings[override].items():
        monkeypatch.setenv(key, value)
    calls = []
    real_run = subprocess.run

    def observe(command, **kwargs):
        calls.append((list(command), dict(kwargs.get("env", os.environ))))
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    payload = {"session_id": "bootstrap-test", "cwd": str(consumer),
               "hook_event_name": "SessionStart" if event == "session_start" else "SessionEnd"}
    with pytest.raises(ValueError, match=r"^Git environment overrides unsupported:"):
        lifecycle.run_lifecycle_event(payload, event_type=event, surface="vscode", dry_run=False)

    assert len(calls) == 1
    argv, child_env = calls[0]
    assert argv[0] == "git" and argv[-3:] == [
        "rev-parse", "--git-path", "hooks/ai-governance-framework-root"]
    assert "--no-optional-locks" in argv and "core.fsmonitor=false" in argv
    assert not any(key.upper().startswith("GIT_") for key in child_env)
    assert _snapshot(consumer) == before
    assert not (consumer / "artifacts").exists() and not (consumer / "memory").exists()
    assert not marker.exists()


def test_bootstrap_disables_repository_configured_fsmonitor(repositories, tmp_path):
    consumer, _ = repositories
    marker, command = _marker_command(tmp_path)
    subprocess.run(["git", "-C", str(consumer), "config", "core.fsmonitor", command], check=True)
    assert lifecycle._git_hook_config_path(consumer) == (
        consumer / ".git/hooks/ai-governance-framework-root").resolve()
    assert not marker.exists()


def test_unisolated_git_dir_override_redirects_discovery(repositories):
    consumer, other = repositories
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(consumer),
         "rev-parse", "--git-path", "hooks/ai-governance-framework-root"],
        env={**os.environ, "GIT_DIR": str(other / ".git")},
        capture_output=True, text=True, check=True,
    )
    assert Path(result.stdout.strip()).resolve() == (
        other / ".git/hooks/ai-governance-framework-root").resolve()


def test_legacy_session_end_isolates_in_process_git_children(repositories, monkeypatch):
    consumer, _ = repositories
    for key, value in VSCODE_COPILOT_GIT_ENV.items():
        monkeypatch.setenv(key, value)
    calls = []
    real_run = subprocess.run

    def observe(command, **kwargs):
        if command and command[0] == "git":
            calls.append((list(command), dict(kwargs.get("env", os.environ))))
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    result = lifecycle.run_lifecycle_event(
        {"sessionId": "legacy-env", "cwd": str(consumer), "hookEventName": "sessionEnd"},
        event_type="session_end", surface="copilot",
    )
    assert result["status"] == "session_end_invoked"
    assert any("check-ignore" in args for args, _ in calls)
    assert all(not any(k.upper().startswith("GIT_") for k in env) for _, env in calls)
