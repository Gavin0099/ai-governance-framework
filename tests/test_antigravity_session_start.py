"""Focused identity and opt-in delivery contracts; no live Antigravity required."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest

from runtime_hooks.adapters.antigravity import session_start
from runtime_hooks.core import memory_delivery
from runtime_hooks.core._canonical_closeout import (
    build_canonical_closeout,
    read_session_envelope,
    write_canonical_closeout,
    write_closeout_completion_marker,
    write_session_envelope,
)

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def delivery_off(monkeypatch):
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)


@pytest.fixture
def repo(tmp_path):
    root = (tmp_path / "consumer space").resolve()
    subprocess.run(["git", "init", str(root)], check=True, capture_output=True)
    return root


def invoke(repo, monkeypatch, capsys, *args, payload=None):
    monkeypatch.setattr(sys, "argv", ["session_start.py", "--project-root", str(repo), *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(
        {"session_id": "session-b", "cwd": str(repo)} if payload is None else payload,
    )))
    code = session_start.main()
    captured = capsys.readouterr()
    return code, json.loads(captured.out), json.loads(captured.err) if captured.err else None


def assert_bound(repo, sid="session-b"):
    bound = read_session_envelope(sid, repo)
    assert bound["schema_version"] == "1.1"
    assert bound["session_id"] == sid
    assert bound["provider"] == "antigravity"
    assert bound["repo_binding"] == {
        "consumer_root": str(repo), "source": "antigravity_session_start",
    }
    pointer = json.loads((repo / "artifacts/runtime/.current-session-id").read_text())
    assert pointer["session_id"] == sid
    assert not (repo / f"artifacts/runtime/sessions/{sid}/.antigravity-start.lock").exists()
    return bound


def test_native_start_to_manual_handoff(repo):
    from governance_tools import manage_agent_closeout as manager

    command = [sys.executable, str(Path(manager.__file__)), "--project-root", str(repo), "--format", "json"]
    manual = subprocess.run(command + ["print-manual", "--agent", "antigravity"], capture_output=True,
                            text=True, check=True)
    assert "handoff --agent antigravity --session-id" in manual.stdout
    handoff = command + ["handoff", "--agent", "antigravity", "--session-id", "source-id"]

    def run_handoff(expected_code):
        completed = subprocess.run(handoff, capture_output=True, text=True)
        assert completed.returncode == expected_code, completed.stderr
        result = json.loads(completed.stdout)
        assert result["formal_closeout"] == "NOT_PERSISTED"
        return result

    assert run_handoff(1)["status"] == "blocked"
    session_start.run({"conversationId": "source-id", "cwd": str(repo)}, repo)
    assert "PLAN.md" in run_handoff(1)["message"]
    (repo / "PLAN.md").write_text("Continue this task only")
    (repo / "memory").mkdir()
    (repo / "memory/01_active_task.md").write_text("Current task")
    result = run_handoff(0)
    assert result["project_root"] == str(repo)
    assert result["sources"] == ["PLAN.md", "memory/01_active_task.md"]
    assert result["status"] == "manual_handoff"
    assert not (repo / "artifacts/runtime/closeouts").exists()
    write_session_envelope("other-agent", repo, provider="codex", bound_consumer_root=repo)
    handoff[-1] = "other-agent"
    assert run_handoff(1)["status"] == "blocked"


def test_bound_conversation_only_runs_in_its_own_worktree(repo, tmp_path):
    sid = "session-b"
    session_start.run({"conversationId": sid, "cwd": str(repo)}, repo)
    source = repo / "artifacts/runtime/sessions" / sid / "session-envelope.json"
    prior_identity = source.read_bytes()
    other = tmp_path / "other worktree"
    nested = repo / "nested"
    for git_root in (other, nested):
        subprocess.run(["git", "init", str(git_root)], check=True, capture_output=True)
    adapter = Path(session_start.__file__).with_name("pre_invocation.py")
    payload = {"conversationId": sid, "cwd": str(repo), "invocationNum": 0,
               "lastUserInput": "Summarize this document"}

    def invoke_pre(workspaces, session=sid):
        completed = subprocess.run(
            [sys.executable, str(adapter)], check=True, capture_output=True,
            input=json.dumps({**payload, "conversationId": session, "workspacePaths": workspaces}).encode(),
        )
        return json.loads(completed.stdout)

    assert "systemMessage" in invoke_pre([str(repo)])["injectSteps"][0]
    for target in (other, nested):
        output = invoke_pre([str(repo), str(target)])
        assert output["terminationBehavior"] == "terminate"
        assert "errorMessage" in output["injectSteps"][0]
    fresh = "fresh-multi-root"
    with pytest.raises(ValueError, match="workspacePaths"):
        session_start.run({"hookEventName": "SessionStart", "conversationId": fresh, "cwd": str(repo),
                           "workspacePaths": [str(repo), str(other)]}, repo)
    assert read_session_envelope(fresh, repo) is None
    assert "terminationBehavior" not in invoke_pre([str(repo), str(other)], fresh)
    assert source.read_bytes() == prior_identity
    assert not (other / "artifacts").exists()
    assert not (repo / "artifacts/runtime/closeouts").exists()


@pytest.mark.parametrize("key", ["session_id", "conversation_id", "conversationId"])
def test_identity_aliases_and_default_off(repo, monkeypatch, capsys, key):
    build = Mock(side_effect=AssertionError("Delivery must stay off"))
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", build)
    code, output, audit = invoke(repo, monkeypatch, capsys,
                                payload={key: "session-b", "cwd": str(repo)})
    assert code == 0 and output == {}
    assert audit["status"] == "created"
    assert "memory_delivery" not in audit
    assert_bound(repo)
    build.assert_not_called()
    assert not (repo / "artifacts/runtime/closeouts").exists()
    assert not (repo / "artifacts/runtime/shared-closeout").exists()


def test_repeated_start_preserves_identity(repo):
    payload = {"session_id": "session-b", "cwd": str(repo)}
    first = session_start.run(payload, repo)
    path = Path(first["session_envelope_path"])
    before = path.read_bytes()
    assert session_start.run(payload, repo)["status"] == "preserved"
    assert path.read_bytes() == before
    assert_bound(repo)


@pytest.mark.parametrize("event", ["Stop", "PostInvocation", "SessionEnd"])
def test_another_native_event_cannot_create_a_session(repo, event):
    with pytest.raises(ValueError, match="Only SessionStart"):
        session_start.run({"conversationId": "source-id", "cwd": str(repo), "hookEventName": event}, repo)
    assert not (repo / "artifacts/runtime").exists()


def test_native_workspace_only_start_and_unnamed_stop(repo):
    start_payload = {"conversationId": "source-id", "workspacePaths": [str(repo)]}
    stop_payload = {**start_payload, "executionNum": 0, "fullyIdle": True,
                    "terminationReason": "NO_TOOL_CALL"}
    with pytest.raises(ValueError, match="Only SessionStart"):
        session_start.run(stop_payload, repo)
    with pytest.raises(ValueError, match="Only SessionStart"):
        session_start.run({**start_payload, "toolCall": {"name": "read_file"}, "stepIdx": 0}, repo)
    assert not (repo / "artifacts/runtime").exists()
    with pytest.raises(ValueError):
        session_start.run({**start_payload, "cwd": None}, repo)
    assert session_start.run(start_payload, repo)["status"] == "created"
    assert_bound(repo, "source-id")


@pytest.mark.parametrize("sid", [None, "", "../escape", "a/b", "CON", 123, "x" * 129])
def test_invalid_identity_fails_before_delivery(repo, monkeypatch, capsys, sid):
    build = Mock()
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", build)
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery",
                                payload={"session_id": sid, "cwd": str(repo)})
    assert code == 1
    assert output["systemMessage"].startswith("Governance SessionStart failed:")
    assert audit is None
    assert not (repo / "artifacts/runtime").exists()
    build.assert_not_called()


@pytest.mark.parametrize("case", [
    "missing_id", "wrong_cwd", "missing_cwd", "non_git", "non_object",
    "null_workspaces", "empty_workspaces", "invalid_workspace",
])
def test_invalid_root_or_payload_fails(repo, tmp_path, monkeypatch, capsys, case):
    other = (tmp_path / "other").resolve()
    other.mkdir()
    payload = {"session_id": "session-b", "cwd": str(repo)}
    if case == "missing_id":
        payload.pop("session_id")
    elif case == "wrong_cwd":
        subprocess.run(["git", "init", str(other)], check=True, capture_output=True)
        payload["cwd"] = str(other)
    elif case == "missing_cwd":
        payload.pop("cwd")
    elif case == "non_git":
        repo = other
        payload["cwd"] = str(other)
    elif case == "non_object":
        payload = []
    elif case == "null_workspaces":
        payload["workspacePaths"] = None
    elif case == "empty_workspaces":
        payload["workspacePaths"] = []
    elif case == "invalid_workspace":
        payload["workspacePaths"] = [False]
    code, output, audit = invoke(repo, monkeypatch, capsys, payload=payload)
    assert code == 1 and audit is None
    assert output["systemMessage"].startswith("Governance SessionStart failed:")
    assert not (repo / "artifacts/runtime").exists()


@pytest.fixture
def prior_closeout(repo, monkeypatch):
    write_session_envelope("session-a", repo, provider="antigravity", bound_consumer_root=repo,
                           started_at=(NOW - timedelta(hours=1)).isoformat())
    (repo / "evidence.txt").write_text("Verified source evidence", encoding="utf-8")
    canonical = build_canonical_closeout(
        session_id="session-a", closed_at=NOW.isoformat(),
        candidate_payload={"task_intent": "Prepare state", "work_summary": "Evidence ready.",
                           "tools_used": [], "artifacts_referenced": ["evidence.txt"], "open_risks": []},
        existing_artifacts=frozenset({"evidence.txt"}), runtime_signals={},
    )
    assert canonical["closeout_status"] == "valid"
    path = write_canonical_closeout(canonical, repo)
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    write_closeout_completion_marker(
        path.stem, repo, [path], canonical_closeout_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        session_binding_verified=True,
    )
    original = memory_delivery.build_memory_delivery

    def fixed_clock(*args, **kwargs):
        assert kwargs["session_id"] is None
        return original(*args, **kwargs, now=NOW)

    monkeypatch.setattr(memory_delivery, "build_memory_delivery", fixed_clock)
    return path


@pytest.mark.parametrize("opt_in", ["flag", "environment", "worktree"])
def test_cross_session_canonical_delivery_exact_envelope(
    repo, monkeypatch, capsys, prior_closeout, opt_in,
):
    if opt_in == "environment":
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    if opt_in == "worktree":
        from governance_tools import hook_infra_installer

        monkeypatch.setattr(hook_infra_installer, "probe_host", lambda *_args, **_kwargs: {
            "version": "1.5.10", "events": None,
        })
        result = hook_infra_installer.install(repo, "antigravity", enable_antigravity_core=True,
                                              enable_memory_delivery=True)
        assert result["status"] == "installed", result
    args = ("--enable-memory-delivery",) if opt_in == "flag" else ()
    old_envelope = repo / "artifacts/runtime/sessions/session-a/session-envelope.json"
    before = {path: path.read_bytes() for path in (prior_closeout, old_envelope)}
    code, output, audit = invoke(repo, monkeypatch, capsys, *args)
    assert code == 0
    expected_payload = (
        "[WORKING_STATE_DATA]\nformat: verified_working_state_data\nsource: canonical_closeout\n"
        f"source_sha256: {hashlib.sha256(before[prior_closeout]).hexdigest()}\n"
        "state: valid\nactive_summary: \"Session closed at 2026-11-28T12:00:00+00:00.\"\n"
        "pressure: NOT_ASSESSED\nverified_path_count: 2\nverified_paths: []"
    )
    assert output == {"injectSteps": [{"systemMessage": {"systemMessage": expected_payload}}]}
    delivery = audit["memory_delivery"]
    assert delivery["inject"] is True and delivery["reason"] == "verified"
    assert delivery["source"] == "canonical_closeout"
    assert delivery["self_cost"]["payload_chars"] == len(expected_payload) <= 600
    assert delivery["self_cost"]["fallback_to_original_read"] is False
    assert_bound(repo)
    assert {path: path.read_bytes() for path in before} == before


def test_native_start_refuses_mixed_worktrees_before_identity_and_delivery(
    repo, tmp_path, monkeypatch, capsys, prior_closeout,
):
    other = tmp_path / "other consumer"
    subprocess.run(["git", "init", str(other)], check=True, capture_output=True)
    marker = repo / "artifacts/runtime/.current-session-id"
    before = {path: path.read_bytes() for path in (marker, prior_closeout)}
    code, output, audit = invoke(
        repo, monkeypatch, capsys, "--enable-memory-delivery",
        payload={"hookEventName": "SessionStart", "conversationId": "session-b",
                 "cwd": str(repo), "workspacePaths": [str(repo), str(other)]},
    )
    assert code == 1 and audit is None
    assert output == {"systemMessage": "Governance SessionStart failed: "
                                      "Payload workspacePaths do not match the installed Git worktree"}
    assert not (repo / "artifacts/runtime/sessions/session-b").exists()
    assert not (other / "artifacts/runtime").exists()
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("case,reason", [
    ("expired", "stale_source"), ("stale_file", "stale_source"),
    ("wrong_workspace", "unverified_session_binding"),
    ("corrupted", "malformed_json"), ("invalid", "invalid_source"),
    ("missing_binding", "unverified_session_binding"),
])
def test_source_failure_preserves_new_identity(
    repo, monkeypatch, capsys, prior_closeout, case, reason,
):
    if case == "stale_file":
        old = (NOW - timedelta(days=31)).timestamp()
        os.utime(prior_closeout, (old, old))
    elif case == "corrupted":
        prior_closeout.write_text("{broken", encoding="utf-8")
    elif case == "invalid":
        prior_closeout.write_text("[]", encoding="utf-8")
    elif case == "expired":
        data = json.loads(prior_closeout.read_text(encoding="utf-8"))
        data["closed_at"] = (NOW - timedelta(days=31)).isoformat()
        prior_closeout.write_text(json.dumps(data), encoding="utf-8")
    else:
        path = repo / "artifacts/runtime/sessions/session-a/session-envelope.json"
        if case == "missing_binding":
            path.unlink()
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["repo_binding"]["consumer_root"] = str(repo.parent)
            path.write_text(json.dumps(data), encoding="utf-8")
    if case != "stale_file":
        os.utime(prior_closeout, (NOW.timestamp(), NOW.timestamp()))
    before = prior_closeout.read_bytes()
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery")
    assert code == 0 and output == {}
    delivery = audit["memory_delivery"]
    assert delivery["inject"] is False and delivery["reason"] == reason
    assert delivery["self_cost"]["fallback_to_original_read"] is True
    assert_bound(repo)
    assert prior_closeout.read_bytes() == before


def test_no_memory_falls_back(repo, monkeypatch, capsys):
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery")
    assert code == 0 and output == {}
    assert audit["memory_delivery"]["inject"] is False
    assert audit["memory_delivery"]["reason"] == "missing_source"
    assert_bound(repo)


@pytest.mark.parametrize("opt_in", ["flag", "environment"])
def test_verified_r2_checkpoint_delivers_cross_session(repo, monkeypatch, capsys, opt_in):
    write_session_envelope("session-a", repo, provider="claude", bound_consumer_root=repo,
                           started_at=(NOW - timedelta(hours=1)).isoformat())

    def persist(relative, data):
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        os.utime(path, (NOW.timestamp(), NOW.timestamp()))
        return path

    candidate = persist("artifacts/runtime/closeout_candidates/session-a/001.json", {
        "session_id": "session-a", "task_intent": "Prepare checkpoint",
        "work_summary": "Checkpoint ready.", "artifacts_referenced": [],
    })
    identity = {"relative_path": candidate.relative_to(repo).as_posix(),
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}
    owner = persist("artifacts/runtime/shared-closeout/owner.json", {
        "schema_version": "1.0", "consumer_root": str(repo), "session_id": "session-a",
        "generation": 1, "state": "OWNED", "hold_reason": None, "candidate_identity": identity,
    })
    checkpoint = persist("artifacts/runtime/session-checkpoints/session-a.json", {
        "session_id": "session-a", "provider": "claude", "consumer_root": str(repo),
        "exited_at": NOW.isoformat(), "candidate": identity,
    })
    before = {path: path.read_bytes() for path in (candidate, owner, checkpoint)}
    original = memory_delivery.build_memory_delivery
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda *args, **kwargs: original(*args, **kwargs, now=NOW))
    if opt_in == "environment":
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    args = ("--enable-memory-delivery",) if opt_in == "flag" else ()
    code, output, audit = invoke(repo, monkeypatch, capsys, *args)
    assert code == 0
    payload = (
        "[WORKING_STATE_DATA]\nformat: verified_working_state_data\nsource: r2_checkpoint\n"
        f"source_sha256: {identity['sha256']}\n"
        "state: checkpointed\nactive_summary: \"Checkpoint recorded at 2026-11-28T12:00:00+00:00.\"\n"
        "pressure: NOT_ASSESSED\nverified_path_count: 2\nverified_paths: []"
    )
    assert output == {"injectSteps": [{"systemMessage": {"systemMessage": payload}}]}
    assert audit["memory_delivery"]["inject"] is True
    assert audit["memory_delivery"]["source"] == "r2_checkpoint"
    assert audit["memory_delivery"]["reason"] == "verified"
    assert_bound(repo)
    assert {path: path.read_bytes() for path in before} == before


@pytest.mark.parametrize("budget,reason", [(1, "payload_budget_exceeded"), (0, "invalid_configuration")])
def test_delivery_budget_falls_back(repo, monkeypatch, capsys, prior_closeout, budget, reason):
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery",
                                "--memory-delivery-max-chars", str(budget))
    assert code == 0 and output == {}
    assert audit["memory_delivery"]["inject"] is False
    assert audit["memory_delivery"]["reason"] == reason
    assert_bound(repo)


@pytest.mark.parametrize("target", ["build_memory_delivery", "format_platform_envelope"])
def test_unexpected_delivery_exception_preserves_identity(repo, monkeypatch, capsys, target):
    monkeypatch.setattr(memory_delivery, target, Mock(side_effect=RuntimeError("injected failure")))
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery")
    assert code == 0 and output == {}
    assert audit["memory_delivery"] == {
        "inject": False, "reason": "unexpected_error:RuntimeError", "source": None, "self_cost": {},
    }
    assert_bound(repo)


def test_empty_envelope_fails_closed(repo, monkeypatch, capsys, prior_closeout):
    monkeypatch.setattr(memory_delivery, "format_platform_envelope", lambda *_: {})
    code, output, audit = invoke(repo, monkeypatch, capsys, "--enable-memory-delivery")
    assert code == 0 and output == {}
    assert audit["memory_delivery"]["inject"] is False
    assert audit["memory_delivery"]["reason"] == "empty_envelope"
    assert_bound(repo)


@pytest.mark.parametrize("value", ["0", "true", "yes", ""])
def test_environment_requires_exact_one(repo, monkeypatch, capsys, value):
    monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", value)
    code, output, audit = invoke(repo, monkeypatch, capsys)
    assert code == 0 and output == {}
    assert "memory_delivery" not in audit


@pytest.mark.parametrize("include_subdir", [False, True])
def test_direct_script_stdin_contract(repo, include_subdir):
    env = dict(os.environ)
    env.pop("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", None)
    workspaces = [str(repo)]
    if include_subdir:
        subdir = repo / "subdir"
        subdir.mkdir()
        workspaces.append(str(subdir))
    result = subprocess.run(
        [sys.executable, str(Path(session_start.__file__).resolve()), "--project-root", str(repo)],
        input=json.dumps({"hookEventName": "SessionStart", "conversationId": "session-b",
                          "cwd": str(repo), "workspacePaths": workspaces}),
        capture_output=True, text=True, env=env, cwd=repo, timeout=20,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {}
    assert json.loads(result.stderr)["status"] == "created"
    assert_bound(repo)
