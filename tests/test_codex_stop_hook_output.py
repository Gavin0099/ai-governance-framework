"""Codex Stop hook output contract (#250).

Codex runs Stop at the end of every turn and reads stdout on exit 0 as its hook-response
JSON: empty stdout is success, a JSON object with fields Codex does not know marks the run
failed. These tests drive the real entry the way the installed hook does
(`--agent-id codex --trigger-mode native_hook`, payload on stdin) and check that:

- a turn with nothing to close is a silent success and writes nothing;
- a prepared session closes out with empty stdout;
- real failures (an unreadable owner record, a HOLD state for this session) still fail.
"""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from governance_tools import shared_closeout_ownership as own
from tests.test_shared_closeout_ownership import owner, prepare, repo, start_session  # noqa: F401

ENTRY = Path(__file__).resolve().parents[1] / "governance_tools" / "session_closeout_entry.py"


def stop(root: Path, sid: str) -> subprocess.CompletedProcess:
    payload = json.dumps({"session_id": sid, "hook_event_name": "Stop", "stop_hook_active": False})
    return subprocess.run(
        [sys.executable, str(ENTRY), "--project-root", str(root), "--format", "json",
         "--agent-id", "codex", "--trigger-mode", "native_hook", "--no-ledger-write"],
        input=payload, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"}, timeout=120,
    )


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for sub in ("artifacts", "memory") for p in (root / sub).rglob("*") if p.is_file()}


def completion(root: Path, sid: str) -> Path:
    return root / "artifacts" / "runtime" / "closeout-completions" / f"{sid}.json"


def test_turn_without_owner_is_a_silent_success_and_writes_nothing(repo):
    start_session(repo, "session-A")
    before = snapshot(repo)

    result = stop(repo, "session-A")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert "nothing to close" in result.stderr
    after = snapshot(repo)
    assert {k: v for k, v in after.items() if not k.endswith("execution.lock")} == \
           {k: v for k, v in before.items() if not k.endswith("execution.lock")}
    assert not completion(repo, "session-A").exists()


def test_legacy_shared_text_without_owner_is_skipped_with_its_reason(repo):
    start_session(repo, "session-A")
    (repo / own.TEXT).parent.mkdir(parents=True, exist_ok=True)
    (repo / own.TEXT).write_text("TASK_INTENT: pre-R2 record\n", encoding="utf-8")

    result = stop(repo, "session-A")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert "legacy shared closeout text is present" in result.stderr


def test_other_sessions_turn_is_silent_and_leaves_the_prepared_owner_untouched(repo):
    prepare(repo, "session-A")
    start_session(repo, "session-B")
    held = owner(repo)

    result = stop(repo, "session-B")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert "another session" in result.stderr
    assert owner(repo) == held
    assert owner(repo)["state"] == "OWNED"
    assert not completion(repo, "session-A").exists()
    assert not completion(repo, "session-B").exists()


def test_prepared_session_closes_out_with_empty_stdout(repo):
    prepare(repo, "session-A")

    result = stop(repo, "session-A")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert "closeout_status=valid" in result.stderr
    assert completion(repo, "session-A").exists()
    assert owner(repo)["state"] == "RELEASED"


def test_released_closeout_reaches_next_sessionstart_after_managed_opt_in(repo, monkeypatch):
    from governance_tools import hook_infra_installer
    from governance_tools.hook_installer import install_governance_hooks

    # Exercise the installer and lifecycle without requiring a native Codex
    # executable on the test runner.
    monkeypatch.setattr(
        hook_infra_installer, "probe_host",
        lambda *_args, **_kwargs: {"version": "0.171.0-alpha.13", "events": {"SessionStart"}},
    )
    framework = ENTRY.parents[1]
    wired = install_governance_hooks(
        repo, framework, include_copilot=False, codex_lifecycle=True,
        repository_identities=["example.invalid/cfi-fixture"],
    )
    assert wired.ok, wired.errors
    opt_in = hook_infra_installer.install(repo, "codex", framework, enable_memory_delivery=True)
    assert opt_in["status"] == "installed", opt_in

    session_a = "aa000000-0000-0000-0000-000000000001"
    session_b = "aa000000-0000-0000-0000-000000000002"
    prepare(repo, session_a)
    closed = stop(repo, session_a)
    assert closed.returncode == 0, closed.stderr
    assert owner(repo)["state"] == "RELEASED"

    session_start = framework / "runtime_hooks/adapters/codex/session_start.py"
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("GIT_", "AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY"))
    }
    opened = subprocess.run(
        [sys.executable, "-B", str(session_start), "--project-root", str(repo)],
        input=json.dumps({"hook_event_name": "SessionStart", "source": "startup",
                          "session_id": session_b, "cwd": str(repo)}),
        cwd=repo, capture_output=True, text=True, encoding="utf-8", env=env, timeout=30,
    )

    assert opened.returncode == 0, opened.stderr
    assert json.loads(opened.stderr)["memory_delivery"]["source"] == "canonical_closeout"
    envelope = json.loads(opened.stdout)["hookSpecificOutput"]
    assert envelope["hookEventName"] == "SessionStart"
    context = envelope["additionalContext"]
    assert f"artifacts/runtime/closeouts/{session_a}.json" in context
    assert "Inspected evidence.txt" not in context


def test_later_turn_of_a_released_session_is_silent_and_writes_nothing(repo):
    prepare(repo, "session-A")
    assert stop(repo, "session-A").returncode == 0
    before = snapshot(repo)

    result = stop(repo, "session-A")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert "already released" in result.stderr
    assert snapshot(repo) == before


def test_hold_state_for_this_session_still_fails(repo):
    prepare(repo, "session-A")
    record = owner(repo)
    record.update(state="HOLD", hold_reason="failed")
    (repo / own.AREA / "owner.json").write_text(json.dumps(record), encoding="utf-8")

    result = stop(repo, "session-A")

    assert result.returncode == 1
    assert not completion(repo, "session-A").exists()


def test_unreadable_owner_record_still_fails(repo):
    prepare(repo, "session-A")
    (repo / own.AREA / "owner.json").write_text("{not json", encoding="utf-8")

    result = stop(repo, "session-A")

    assert result.returncode == 1
    assert not completion(repo, "session-A").exists()
