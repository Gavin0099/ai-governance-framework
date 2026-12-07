"""Regression coverage for the worktree memory boundary and R2 preflight."""
import os
from pathlib import Path
import subprocess
import json
import sys

import pytest

from governance_tools import prepare_closeout_candidate as preparation
from governance_tools.memory_record import _ensure_memory_write_path
from memory_pipeline.memory_promoter import promote_candidate
from memory_pipeline.session_snapshot import create_session_snapshot
from runtime_hooks.adapters.copilot import lifecycle
from tests.test_prepare_stop_framework_binding import (  # noqa: F401
    consumer_repo, framework_versions, SUBMODULE, _env,
)


FRAMEWORK = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def clean_git_environment(monkeypatch):
    for key in os.environ:
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)


def init_repo(path):
    path.mkdir()
    subprocess.run(["git", "init", "--quiet", str(path)], check=True, capture_output=True)
    return path.resolve()


def link_directory(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)


def test_external_session_end_is_unsupported_without_writes(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "upstream")
    other = tmp_path / "other"
    other.mkdir()
    marker = other / "keep.txt"
    marker.write_text("unchanged")
    link_directory(root / "memory", other)
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(preparation, "__file__", str(framework / "governance_tools/prepare_closeout_candidate.py"))
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _: framework)
    result = lifecycle.run_lifecycle_event(
        {"session_id": "external", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK"
    assert result["persistence"] == "NOT PERSISTED" and not result["ok"]
    assert "external framework binding not admitted" in result["reason"]
    assert list(other.iterdir()) == [marker] and marker.read_text() == "unchanged"


def test_redirected_memory_blocks_writer_and_snapshot(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        _ensure_memory_write_path(root, root / "memory" / "2026-12-07.md")
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        create_session_snapshot(root / "memory", "task", "summary", "text", "low", "auto")
    assert list(other.iterdir()) == []


def test_pre_resolved_foreign_memory_root_is_blocked(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other_memory = tmp_path / "other" / "memory"
    other_memory.mkdir(parents=True)
    link_directory(root / "memory", other_memory)
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        create_session_snapshot((root / "memory").resolve(), "task", "summary", "text", "low", "auto",
                                project_root=root)
    assert list(other_memory.iterdir()) == []


def test_snapshot_cli_rejects_resolved_foreign_memory(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other_memory = tmp_path / "other" / "memory"
    other_memory.mkdir(parents=True)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(FRAMEWORK)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "memory_pipeline.session_snapshot", "--memory-root",
         str(other_memory.resolve()), "--task", "task", "--summary", "summary"],
        cwd=root, env=env, text=True, capture_output=True,
    )
    assert result.returncode != 0
    assert "CROSS_WORKTREE_MEMORY_WRITE_BLOCKED" in result.stderr
    assert list(other_memory.iterdir()) == []


def test_promoter_rejects_redirected_memory_before_any_write(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    candidate = root / "candidate.json"
    candidate.write_text('{"task": "task"}', encoding="utf-8")
    before = candidate.read_bytes()
    with pytest.raises(ValueError, match="CROSS_WORKTREE_MEMORY_WRITE_BLOCKED"):
        promote_candidate(root / "memory", candidate, "reviewer", project_root=root)
    assert list(other.iterdir()) == []
    assert candidate.read_bytes() == before


def test_preflight_git_disables_fsmonitor(tmp_path, monkeypatch):
    root = init_repo(tmp_path / "repo")
    real_run = subprocess.run
    commands = []

    def record_run(command, **kwargs):
        commands.append(command)
        return real_run(command, **kwargs)

    monkeypatch.setattr(preparation.subprocess, "run", record_run)
    assert preparation._git(root, "status", "--porcelain=v1") == ""
    command = commands[0]
    index = command.index("core.fsmonitor=false")
    assert command[index - 1] == "-c"
    assert index < command.index("status")
    assert "--no-optional-locks" in command


def test_preflight_classifies_self_external_and_error_read_only(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "external")
    before = set(root.iterdir())
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(preparation, "__file__", str(framework / "governance_tools/prepare_closeout_candidate.py"))
    self_result = preparation.preflight_r2_consumer_capability(framework, framework)
    assert self_result["status"] == "R2_SUPPORTED", self_result
    assert preparation.preflight_r2_consumer_capability(root, framework)["status"] == "R2_UNSUPPORTED_EXTERNAL_FRAMEWORK"
    assert preparation.preflight_r2_consumer_capability(root / "missing", framework)["status"] == "R2_PREFLIGHT_ERROR"
    assert set(root.iterdir()) == before


def test_preflight_error_does_not_dispatch_session_end(tmp_path, monkeypatch, framework_versions):
    root = init_repo(tmp_path / "consumer")
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    framework = framework_versions["repo"].resolve()
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _: framework)
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": "R2_PREFLIGHT_ERROR", "reason": "validation unavailable"})
    before = set(root.iterdir())
    result = lifecycle.run_lifecycle_event(
        {"session_id": "error", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert not result["ok"] and result["status"] == "R2_PREFLIGHT_ERROR"
    assert result["persistence"] == "NOT PERSISTED"
    assert set(root.iterdir()) == before
    assert list(other.iterdir()) == []


@pytest.mark.parametrize("capability", ["R2_SUPPORTED", "R2_PREFLIGHT_ERROR"])
def test_local_memory_legacy_session_end_ignores_r2_capability(tmp_path, monkeypatch, capability):
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": capability, "reason": "test"})
    calls = []
    monkeypatch.setattr(lifecycle, "_run_session_end",
                        lambda *a, **kw: calls.append((a, kw)) or {"ok": True})
    result = lifecycle.run_lifecycle_event(
        {"session_id": "legacy", "cwd": str(tmp_path), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "session_end_invoked" and result["ok"]
    assert len(calls) == 1


def test_redirected_memory_blocks_even_supported_legacy_fallback(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    link_directory(root / "memory", other)
    monkeypatch.setattr(preparation, "preflight_r2_consumer_capability",
                        lambda *_: {"status": "R2_SUPPORTED"})
    monkeypatch.setattr(lifecycle, "_run_session_end",
                        lambda *_a, **_kw: pytest.fail("redirected memory must not be written"))
    result = lifecycle.run_lifecycle_event(
        {"session_id": "redirected", "cwd": str(root), "hook_event_name": "sessionEnd"},
        event_type="session_end", surface="copilot")
    assert result["status"] == "R2_UNSUPPORTED_REDIRECTED_MEMORY"
    assert not result["ok"] and result["persistence"] == "NOT PERSISTED"
    assert list(other.iterdir()) == []


def test_pinned_consumer_preflight_and_missing_candidate_session_end(consumer_repo):
    root = consumer_repo
    framework = root / SUBMODULE
    code = (
        "import json,sys; from pathlib import Path; "
        "from governance_tools.prepare_closeout_candidate import preflight_r2_consumer_capability; "
        "from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event; "
        "root=Path(sys.argv[1]); fw=Path(sys.argv[2]); "
        "print(json.dumps(preflight_r2_consumer_capability(root,fw))); "
        "print(json.dumps(run_lifecycle_event({'session_id':'missing-candidate',"
        "'cwd':str(root),'hook_event_name':'sessionEnd'},event_type='session_end',surface='copilot')))"
    )
    env = _env()
    env["PYTHONPATH"] = str(framework)
    env["AI_GOVERNANCE_FRAMEWORK_ROOT"] = str(framework)
    result = subprocess.run([sys.executable, "-B", "-c", code, str(root), str(framework)],
                            cwd=root, env=env, text=True, encoding="utf-8", capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    preflight, end = (json.loads(line) for line in result.stdout.splitlines())
    assert preflight["status"] == "R2_SUPPORTED"
    assert end["status"] == "session_end_invoked" and not end["ok"]
    assert any("FAIL_CLOSED_CLOSEOUT_MISSING" in p.read_text(encoding="utf-8")
               for p in (root / "memory").glob("????-??-??.md"))


def test_older_framework_without_preflight_preserves_closeout(consumer_repo):
    root = consumer_repo
    framework = root / SUBMODULE
    code = (
        "import json,sys; from pathlib import Path; "
        "from governance_tools import prepare_closeout_candidate as p; "
        "del p.preflight_r2_consumer_capability; "
        "from runtime_hooks.adapters.copilot.lifecycle import run_lifecycle_event; "
        "root=Path(sys.argv[1]); "
        "print(json.dumps(run_lifecycle_event({'session_id':'missing-candidate',"
        "'cwd':str(root),'hook_event_name':'sessionEnd'},event_type='session_end',surface='copilot')))"
    )
    env = _env()
    env["PYTHONPATH"] = str(framework)
    env["AI_GOVERNANCE_FRAMEWORK_ROOT"] = str(framework)
    result = subprocess.run([sys.executable, "-B", "-c", code, str(root)],
                            cwd=root, env=env, text=True, encoding="utf-8", capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    end = json.loads(result.stdout)
    assert end["status"] == "session_end_invoked" and not end["ok"]
    assert any("FAIL_CLOSED_CLOSEOUT_MISSING" in p.read_text(encoding="utf-8")
               for p in (root / "memory").glob("????-??-??.md"))
