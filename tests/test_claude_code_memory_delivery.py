"""Owner-authorized B1: optional Claude delivery preserves lifecycle semantics.

Real Git roots and canonical/checkpoint evidence exercise the delivery boundary;
only the delivery clock is fixed. CLI output expectations come from the existing
Claude transport contract and the Owner's default-OFF acceptance criteria.
"""
from __future__ import annotations

import builtins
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

from runtime_hooks.adapters.claude_code import session_lifecycle as lc
from runtime_hooks.core import memory_delivery as md
from runtime_hooks.core._canonical_closeout import (
    build_canonical_closeout,
    read_session_envelope,
    write_canonical_closeout,
    write_closeout_completion_marker,
    write_session_envelope,
)

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
PRIOR = "2026-11-29-01"
CURRENT = "session-b"
CHECKPOINT_SUMMARY = "Verified checkpoint summary."


def _payload(root, source="startup", event="SessionStart", sid=CURRENT):
    return {"hook_event_name": event, "source": source, "session_id": sid, "cwd": str(root)}


def _invoke(root, monkeypatch, *flags, payload=None, event="session_start"):
    stdout, stderr = io.StringIO(), io.StringIO()
    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(
            json.dumps(payload if payload is not None else _payload(root)).encode("utf-8"))))
        streams.setattr(sys, "stdout", stdout)
        streams.setattr(sys, "stderr", stderr)
        code = lc.main(["--event", event, "--project-root", str(root), *flags])
    return code, stdout.getvalue(), stderr.getvalue()


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    return path


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    root = (tmp_path / "Claude consumer").resolve()
    root.mkdir()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True, capture_output=True)
    subprocess.run([
        "git", "-C", str(root), "-c", "user.name=B1 fixture", "-c",
        "user.email=b1@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "--allow-empty", "--quiet", "-m", "B1 fixture",
    ], check=True, capture_output=True)
    return root


@pytest.fixture
def delivery_clock(monkeypatch):
    original = md.build_memory_delivery

    def fixed_clock(*args, **kwargs):
        return original(*args, **kwargs, now=NOW)

    build = Mock(side_effect=fixed_clock)
    monkeypatch.setattr(md, "build_memory_delivery", build)
    return build


@pytest.fixture(params=["flag", "env", "worktree"])
def opt_in(request, monkeypatch, repo):
    if request.param == "env":
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
        return []
    if request.param == "worktree":
        from runtime_hooks.core._bound_session_start import MEMORY_DELIVERY_OPT_IN, memory_delivery_opt_in_path

        memory_delivery_opt_in_path(repo, "claude").write_bytes(MEMORY_DELIVERY_OPT_IN)
        return []
    return ["--enable-memory-delivery"]


def _source_envelope(root, provider="claude"):
    write_session_envelope(PRIOR, root, provider=provider, bound_consumer_root=root,
                           started_at=(NOW - timedelta(hours=1)).isoformat())


def _canonical(repo, provider="claude", closed_at=NOW):
    _source_envelope(repo, provider)
    (repo / "evidence.txt").write_text("Prior verified evidence.\n", encoding="utf-8")
    canonical = build_canonical_closeout(
        session_id=PRIOR, closed_at=closed_at.isoformat(),
        candidate_payload={"task_intent": "Deliver prior state", "work_summary": "Prior work verified.",
                           "tools_used": [], "artifacts_referenced": ["evidence.txt"], "open_risks": []},
        existing_artifacts=frozenset({"evidence.txt"}), runtime_signals={},
    )
    assert canonical["closeout_status"] == "valid"
    path = write_canonical_closeout(canonical, repo)
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    write_closeout_completion_marker(
        PRIOR, repo, [path], canonical_closeout_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        session_binding_verified=True,
    )
    return path


@pytest.fixture
def canonical(repo):
    return _canonical(repo)


@pytest.fixture
def checkpoint(repo):
    _source_envelope(repo)
    candidate = _write(repo / lc.CANDIDATES_DIR / PRIOR / "001.json", {
        "session_id": PRIOR, "task_intent": "Save prior progress",
        "work_summary": CHECKPOINT_SUMMARY, "artifacts_referenced": [],
    })
    identity = {"relative_path": candidate.relative_to(repo).as_posix(),
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}
    _write(repo / lc.OWNER_RECORD, {
        "schema_version": "1.0", "consumer_root": str(repo), "session_id": PRIOR,
        "generation": 1, "state": "OWNED", "hold_reason": None, "candidate_identity": identity,
    })
    path = _write(repo / lc.CHECKPOINTS_DIR / f"{PRIOR}.json", {
        "session_id": PRIOR, "provider": "claude", "consumer_root": str(repo),
        "exited_at": NOW.isoformat(), "candidate": identity,
    })
    return path, candidate


def _assert_delivery(invocation, source, digest):
    code, stdout, stderr = invocation
    assert code == 0
    audit = json.loads(stderr)
    output = json.loads(stdout)
    assert set(output) == {"hookSpecificOutput"}
    hook = output["hookSpecificOutput"]
    assert set(hook) == {"hookEventName", "additionalContext"}
    assert hook["hookEventName"] == "SessionStart"
    original, payload = hook["additionalContext"].split("\n\n[WORKING_STATE_DATA]\n")
    assert original == audit["additional_context"]
    assert "Governance" in original and CURRENT in original
    assert f"source: {source}\n" in payload
    assert f"source_sha256: {digest}\n" in payload
    assert len("[WORKING_STATE_DATA]\n" + payload) <= 600
    metadata = audit["memory_delivery"]
    assert set(metadata) == {"inject", "reason", "source", "self_cost"}
    assert metadata["inject"] is True and metadata["reason"] == "verified"
    assert metadata["source"] == source
    assert metadata["self_cost"]["fallback_to_original_read"] is False
    assert (audit["binding"], audit["identity_status"]) == ("root_bound", "created")
    return audit


@pytest.mark.parametrize("env", [None, "0", "true"])
def test_default_off_preserves_exact_output_and_never_imports_delivery(repo, monkeypatch, canonical, env):
    if env is not None:
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", env)
    # A repeated startup yields the same preserved identity as the baseline call.
    lc.session_start(_payload(repo), repo)
    baseline = lc.session_start(_payload(repo), repo)
    original_import = builtins.__import__

    def reject_delivery(name, *args, **kwargs):
        assert name != "runtime_hooks.core.memory_delivery"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_delivery)
    code, stdout, stderr = _invoke(repo, monkeypatch)
    assert code == 0 and stderr == ""
    assert stdout == json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart", "additionalContext": baseline["additional_context"],
    }}, ensure_ascii=True) + "\n"
    assert "memory_delivery" not in stdout


def test_cross_session_canonical_delivery_preserves_new_identity(
    repo, monkeypatch, canonical, delivery_clock, opt_in,
):
    source_envelope = repo / lc.SESSIONS_DIR / PRIOR / "session-envelope.json"
    before = {path: path.read_bytes() for path in (canonical, source_envelope)}
    audit = _assert_delivery(_invoke(repo, monkeypatch, *opt_in), "canonical_closeout",
                             hashlib.sha256(before[canonical]).hexdigest())
    delivery_clock.assert_called_once_with(repo, session_id=None, max_chars=600)
    assert audit["session_id"] == CURRENT
    assert read_session_envelope(CURRENT, repo)["provider"] == "claude"
    pointer = json.loads((repo / "artifacts/runtime/.current-session-id").read_text())
    assert pointer["session_id"] == CURRENT
    assert {path: path.read_bytes() for path in before} == before


def test_cross_session_checkpoint_delivery(repo, monkeypatch, checkpoint, delivery_clock, opt_in):
    path, candidate = checkpoint
    before = {p: p.read_bytes() for p in (path, candidate)}
    digest = hashlib.sha256(before[candidate]).hexdigest()
    assert CHECKPOINT_SUMMARY in lc.build_readback(repo, PRIOR, "resume")["summary"]
    invocation = _invoke(repo, monkeypatch, *opt_in)
    audit = _assert_delivery(invocation, "r2_checkpoint", digest)
    context = json.loads(invocation[1])["hookSpecificOutput"]["additionalContext"]
    assert CHECKPOINT_SUMMARY not in context
    assert CHECKPOINT_SUMMARY not in invocation[2]
    assert context.count(digest) == 1
    pointer = path.relative_to(repo).as_posix()
    assert context.count(pointer) == 1
    assert json.loads((repo / pointer).read_bytes())["candidate"]["sha256"] == digest
    assert audit["memory_delivery"]["self_cost"]["payload_chars"] == len(
        context[context.index("[WORKING_STATE_DATA]"):])
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("provider", ["codex", "github-copilot-vscode", "github-copilot", "antigravity"])
@pytest.mark.parametrize("tampered", [False, True])
def test_startup_discovers_cross_provider_canonical_after_empty_claude_exit(
    repo, monkeypatch, delivery_clock, provider, tampered,
):
    canonical = _canonical(repo, provider, NOW - timedelta(minutes=5))
    exited = "empty-claude-source"
    write_session_envelope(exited, repo, provider="claude", bound_consumer_root=repo,
                           started_at=(NOW - timedelta(minutes=10)).isoformat())
    _write(repo / lc.CHECKPOINTS_DIR / f"{exited}.json", {
        "schema_version": "1.0", "session_id": exited, "provider": "claude", "consumer_root": str(repo),
        "exited_at": NOW.isoformat(), "candidate": None, "candidate_rejected": None,
    })
    digest = hashlib.sha256(canonical.read_bytes()).hexdigest()
    if tampered:
        _write(canonical, {**json.loads(canonical.read_bytes()), "work_summary": "Changed after completion"})
    invocation = _invoke(repo, monkeypatch, "--enable-memory-delivery")
    if tampered:
        code, stdout, stderr = invocation
        assert code == 0
        assert "[WORKING_STATE_DATA]" not in stdout
        assert canonical.relative_to(repo).as_posix() not in stdout
        metadata = json.loads(stderr)["memory_delivery"]
        assert metadata["inject"] is False and metadata["reason"] == "canonical_closeout_mismatch"
        assert metadata["self_cost"]["fallback_to_original_read"] is True
    else:
        _assert_delivery(invocation, "canonical_closeout", digest)
        assert canonical.relative_to(repo).as_posix() in invocation[1]
    assert read_session_envelope(CURRENT, repo)["provider"] == "claude"


@pytest.mark.parametrize("case,reason", [
    ("wrong_tree", "workspace_mismatch"),
    ("stale_candidate", "stale_source"),
    ("missing_owner", "checkpoint_mismatch"),
    ("missing_hash", "checkpoint_mismatch"),
    ("changed_hash", "checkpoint_mismatch"),
    ("revoked_authority", "insufficient_authority"),
    ("hold", "hold"),
    ("budget", "payload_budget_exceeded"),
])
def test_rejected_checkpoint_never_leaks_through_legacy(
    repo, monkeypatch, checkpoint, delivery_clock, case, reason,
):
    path, candidate = checkpoint
    owner_path = repo / lc.OWNER_RECORD
    owner = json.loads(owner_path.read_bytes())
    flags = ["--enable-memory-delivery"]
    if case in {"wrong_tree", "hold"}:
        # The legacy reader can recover the same SHA from a released generation.
        _write(repo / lc.RELEASES_DIR / "1.json", {**owner, "state": "RELEASED"})
        if case == "wrong_tree":
            owner["consumer_root"] = str(repo.parent)
        else:
            owner.update(generation=2, state="HOLD", hold_reason="closeout_pending")
        _write(owner_path, owner)
    elif case == "stale_candidate":
        old = (NOW - timedelta(days=31)).timestamp()
        os.utime(candidate, (old, old))
    elif case == "missing_owner":
        owner_path.unlink()
    elif case == "missing_hash":
        del owner["candidate_identity"]["sha256"]
        _write(owner_path, owner)
    elif case == "changed_hash":
        owner["candidate_identity"]["sha256"] = "0" * 64
        _write(owner_path, owner)
    elif case == "revoked_authority":
        _write(owner_path, {**owner, "resolution_state": "insufficient_authority"})
    else:
        flags += ["--memory-delivery-max-chars", "1"]

    if case in {"wrong_tree", "stale_candidate", "revoked_authority", "hold", "budget"}:
        assert CHECKPOINT_SUMMARY in lc.build_readback(repo, PRIOR, "resume")["summary"]
    before = {p: p.read_bytes() for p in (path, candidate)}
    code, stdout, stderr = _invoke(repo, monkeypatch, *flags)
    assert code == 0
    audit = json.loads(stderr)
    assert (audit["binding"], audit["identity_status"]) == ("root_bound", "created")
    assert audit["memory_delivery"]["inject"] is False
    assert audit["memory_delivery"]["reason"] == reason
    context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
    assert "[WORKING_STATE_DATA]" not in context
    assert CHECKPOINT_SUMMARY not in context and CHECKPOINT_SUMMARY not in stderr
    assert candidate.relative_to(repo).as_posix() not in context
    if case == "hold":
        assert "still owns the shared closeout (state=HOLD)" in context
        assert json.loads(owner_path.read_bytes()) == owner
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize("case,reason", [
    ("stale_timestamp", "stale_source"), ("stale_mtime", "stale_source"),
    ("workspace", "workspace_mismatch"), ("corrupt", "malformed_json"),
    ("invalid", "unverified_closeout"), ("conflicting", "inconsistent"),
    ("missing", "missing_source"),
    ("missing_receipt", "missing_completion_receipt"),
    ("empty_digest", "unverified_closeout"),
    ("legacy_receipt", "unverified_closeout"),
    ("tampered", "canonical_closeout_mismatch"),
])
def test_rejected_source_preserves_original_flow(
    repo, monkeypatch, canonical, delivery_clock, opt_in, case, reason,
):
    data = json.loads(canonical.read_text())
    if case == "stale_timestamp":
        data["closed_at"] = (NOW - timedelta(days=31)).isoformat()
        _write(canonical, data)
    elif case == "stale_mtime":
        old = (NOW - timedelta(days=31)).timestamp()
        os.utime(canonical, (old, old))
    elif case == "workspace":
        # A present checkpoint from a foreign root must block older valid memory.
        _write(repo / lc.CHECKPOINTS_DIR / f"{PRIOR}.json", {
            "session_id": PRIOR, "provider": "claude", "consumer_root": str(repo / "other"),
            "exited_at": NOW.isoformat(),
        })
    elif case == "corrupt":
        canonical.write_bytes(b"{corrupted")
    elif case == "invalid":
        data["closeout_status"] = "invalid"
        _write(canonical, data)
    elif case == "conflicting":
        _write(canonical.with_name("other-session.json"), {**data, "session_id": "other-session"})
    elif case == "tampered":
        _write(canonical, {**data, "work_summary": "Changed after completion"})
    elif case in {"missing_receipt", "empty_digest", "legacy_receipt"}:
        marker = repo / "artifacts/runtime/closeout-completions" / canonical.name
        if case == "missing_receipt":
            marker.unlink()
        else:
            marker_data = json.loads(marker.read_bytes())
            if case == "empty_digest":
                marker_data["canonical_closeout_sha256"] = ""
            else:
                del marker_data["canonical_closeout_sha256"]
            _write(marker, marker_data)
    else:
        canonical.unlink()
    lc.session_start(_payload(repo), repo)
    baseline = lc.session_start(_payload(repo), repo)
    code, stdout, stderr = _invoke(repo, monkeypatch, *opt_in)
    assert code == 0
    assert json.loads(stdout)["hookSpecificOutput"]["additionalContext"] == baseline["additional_context"]
    audit = json.loads(stderr)
    assert audit["binding"] == "root_bound" and audit["identity_status"] == "preserved"
    metadata = audit["memory_delivery"]
    assert metadata["inject"] is False and metadata["reason"] == reason
    assert metadata["self_cost"]["fallback_to_original_read"] is True
    assert "[WORKING_STATE_DATA]" not in stdout


@pytest.mark.parametrize("source", ["resume", "compact"])
@pytest.mark.parametrize("existing", [True, False])
def test_continuing_sources_keep_identity_semantics(
    repo, monkeypatch, canonical, delivery_clock, opt_in, source, existing,
):
    if existing:
        lc.session_start(_payload(repo), repo)
    path = repo / lc.SESSIONS_DIR / CURRENT / "session-envelope.json"
    before = path.read_bytes() if existing else None
    baseline = lc.session_start(_payload(repo, source), repo)
    if not existing:
        original_import = builtins.__import__

        def reject_delivery(name, *args, **kwargs):
            assert name != "runtime_hooks.core.memory_delivery"
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", reject_delivery)
    code, stdout, stderr = _invoke(repo, monkeypatch, *opt_in, payload=_payload(repo, source))
    assert code == 0
    context = json.loads(stdout)["hookSpecificOutput"]["additionalContext"]
    if existing:
        audit = json.loads(stderr)
        assert (audit["binding"], audit["identity_status"]) == ("root_bound", "preserved")
        assert audit["memory_delivery"]["inject"] is True
        delivery_clock.assert_called_once_with(repo, session_id=None, max_chars=600)
        assert context.startswith(baseline["additional_context"] + "\n\n[WORKING_STATE_DATA]\n")
    else:
        assert (baseline["binding"], baseline["identity_status"]) == ("UNKNOWN", "not_established")
        delivery_clock.assert_not_called()
        assert stderr == ""
        assert context == baseline["additional_context"]
        assert "[WORKING_STATE_DATA]" not in stdout
    assert (path.read_bytes() if path.exists() else None) == before


def test_stderr_write_failure_preserves_session_start_output(
    repo, monkeypatch, canonical, delivery_clock, opt_in,
):
    lc.session_start(_payload(repo), repo)
    baseline = lc.session_start(_payload(repo), repo)
    stdout = io.StringIO()
    stderr = Mock(spec=io.StringIO)
    stderr.write.side_effect = OSError("stderr unavailable")
    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(
            json.dumps(_payload(repo)).encode("utf-8"))))
        streams.setattr(sys, "stdout", stdout)
        streams.setattr(sys, "stderr", stderr)
        code = lc.main(["--event", "session_start", "--project-root", str(repo), *opt_in])
    assert code == 0
    stderr.write.assert_called_once()
    output = json.loads(stdout.getvalue())
    assert set(output) == {"hookSpecificOutput"}
    hook = output["hookSpecificOutput"]
    assert set(hook) == {"hookEventName", "additionalContext"}
    assert hook["hookEventName"] == "SessionStart"
    assert hook["additionalContext"].startswith(
        baseline["additional_context"] + "\n\n[WORKING_STATE_DATA]\n")
    delivery_clock.assert_called_once_with(repo, session_id=None, max_chars=600)


def test_session_end_opt_in_never_imports_delivery(repo, monkeypatch):
    lc.session_start(_payload(repo), repo)
    monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    original_import = builtins.__import__

    def reject_delivery(name, *args, **kwargs):
        assert name != "runtime_hooks.core.memory_delivery"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_delivery)
    assert _invoke(repo, monkeypatch, "--enable-memory-delivery", event="session_end",
                   payload=_payload(repo, event="SessionEnd")) == (0, "", "")
    checkpoint = json.loads((repo / lc.CHECKPOINTS_DIR / f"{CURRENT}.json").read_text())
    assert checkpoint["session_id"] == CURRENT and checkpoint["candidate"] is None
    assert "memory_delivery" not in checkpoint


def test_unexpected_delivery_error_keeps_success_and_original_context(repo, monkeypatch, opt_in):
    build = Mock(side_effect=RuntimeError("unexpected"))
    monkeypatch.setattr(md, "build_memory_delivery", build)
    code, stdout, stderr = _invoke(repo, monkeypatch, *opt_in)
    assert code == 0
    audit = json.loads(stderr)
    assert audit["binding"] == "root_bound" and audit["identity_status"] == "created"
    assert json.loads(stdout)["hookSpecificOutput"]["additionalContext"] == audit["additional_context"]
    assert audit["memory_delivery"] == {
        "inject": False, "reason": "unexpected_error:RuntimeError", "source": None, "self_cost": {},
    }
    assert read_session_envelope(CURRENT, repo)["provider"] == "claude"


def test_identity_failure_precedes_optional_import(repo, monkeypatch, opt_in):
    original_import = builtins.__import__

    def reject_delivery(name, *args, **kwargs):
        assert name != "runtime_hooks.core.memory_delivery"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_delivery)
    code, stdout, stderr = _invoke(repo, monkeypatch, *opt_in, payload=_payload(repo, sid="../unsafe"))
    assert code == 1 and stdout == ""
    assert stderr.startswith("[governance] Claude session_start failed: Missing or unsafe session_id")
    assert not (repo / "artifacts").exists()


@pytest.mark.parametrize("budget,reason", [(1, "payload_budget_exceeded"), (0, "invalid_configuration")])
def test_cli_budget_falls_back_without_truncating_context(
    repo, monkeypatch, canonical, delivery_clock, budget, reason,
):
    code, stdout, stderr = _invoke(repo, monkeypatch, "--enable-memory-delivery",
                                   "--memory-delivery-max-chars", str(budget))
    assert code == 0
    audit = json.loads(stderr)
    assert audit["memory_delivery"]["inject"] is False
    assert audit["memory_delivery"]["reason"] == reason
    assert json.loads(stdout)["hookSpecificOutput"]["additionalContext"] == audit["additional_context"]
    delivery_clock.assert_called_once_with(repo, session_id=None, max_chars=budget)


def test_empty_platform_context_falls_back(repo, monkeypatch):
    monkeypatch.setattr(md, "build_memory_delivery", Mock(return_value={
        "inject": True, "reason": "verified", "payload": "source: canonical_closeout",
        "self_cost": {"fixture": True},
    }))
    formatter = Mock(return_value={"hookSpecificOutput": {"additionalContext": ""}})
    monkeypatch.setattr(md, "format_platform_envelope", formatter)
    code, stdout, stderr = _invoke(repo, monkeypatch, "--enable-memory-delivery")
    assert code == 0
    audit = json.loads(stderr)
    assert audit["memory_delivery"] == {
        "inject": False, "reason": "empty_envelope", "source": "canonical_closeout",
        "self_cost": {"fixture": True},
    }
    assert json.loads(stdout)["hookSpecificOutput"]["additionalContext"] == audit["additional_context"]
    assert formatter.call_args.args[1] == "claude_code"
