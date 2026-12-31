"""Independent VS Code and CLI acceptance for optional SessionStart memory delivery.

Real Git roots, runtime identities and canonical/R2 source bytes exercise the
adapter-to-core boundary. No live Copilot client or user memory is consulted.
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

from governance_tools.hook_installer import COPILOT_CLI_HOOK_TEMPLATE_REL
from runtime_hooks.adapters.copilot import lifecycle
from runtime_hooks.core import _canonical_closeout as canonical
from runtime_hooks.core import memory_delivery

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)
SOURCE_SID = "previous-session"
CURRENT_SID = "new-copilot-session"


def _json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    os.utime(path, (NOW.timestamp(), NOW.timestamp()))
    return path


@pytest.fixture(params=["vscode", "copilot"], ids=["vscode", "copilot-cli"])
def surface(request):
    return request.param


@pytest.fixture
def consumer(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.upper().startswith("GIT_"):
            monkeypatch.delenv(name)
    monkeypatch.delenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", raising=False)
    monkeypatch.setenv("COPILOT_HOME", str(tmp_path / "copilot-home"))
    root = (tmp_path / "consumer").resolve()
    root.mkdir()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=Fixture", "-c",
         "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=NUL" if sys.platform == "win32" else "core.hooksPath=/dev/null",
         "commit", "--allow-empty", "-qm", "fixture"],
        check=True, capture_output=True,
    )
    # Real managed CLI wiring makes the existing session-id context eligible.
    hooks = root / ".github/hooks"
    hooks.mkdir(parents=True)
    (hooks / "ai-governance-lifecycle.py").write_bytes(Path(lifecycle.__file__).read_bytes())
    (hooks / "ai-governance-copilot.json").write_bytes((ROOT / COPILOT_CLI_HOOK_TEMPLATE_REL).read_bytes())
    monkeypatch.setattr(lifecycle, "resolve_framework_root", lambda _root: ROOT)
    # Control only the core clock; retain real verification and projection.
    build = memory_delivery.build_memory_delivery
    monkeypatch.setattr(memory_delivery, "build_memory_delivery",
                        lambda *args, **kwargs: build(*args, now=NOW, **kwargs))
    return root


def _payload(root, surface, event="session_start"):
    if surface == "vscode":
        return {"cwd": str(root), "session_id": CURRENT_SID,
                "hook_event_name": {"session_start": "SessionStart", "session_end": "SessionEnd",
                                    "agent_stop": "Stop"}[event]}
    state = Path(os.environ["COPILOT_HOME"]) / "session-state" / CURRENT_SID
    state.mkdir(parents=True, exist_ok=True)
    (state / "workspace.yaml").write_text(
        f"id: {CURRENT_SID}\nclient_name: github/cli\n", encoding="utf-8",
    )
    return {"cwd": str(root), "sessionId": CURRENT_SID,
            "hookEventName": {"session_start": "sessionStart", "session_end": "sessionEnd",
                              "agent_stop": "agentStop"}[event]}


def _source(root, kind="canonical"):
    canonical.write_session_envelope(
        SOURCE_SID, root, provider="claude" if kind == "r2" else "codex",
        started_at=(NOW - timedelta(hours=1)).isoformat(), bound_consumer_root=root,
    )
    if kind == "canonical":
        (root / "evidence.txt").write_text("State inspected\n", encoding="utf-8")
        record = canonical.build_canonical_closeout(
            session_id=SOURCE_SID, closed_at=NOW.isoformat(),
            candidate_payload={"task_intent": "Inspect state", "work_summary": "State inspected",
                               "tools_used": [], "artifacts_referenced": ["evidence.txt"], "open_risks": []},
            existing_artifacts=frozenset({"evidence.txt"}), runtime_signals={},
        )
        assert record["closeout_status"] == "valid"
        path = _json(root / f"artifacts/runtime/closeouts/{SOURCE_SID}.json", record)
        canonical.write_closeout_completion_marker(
            SOURCE_SID, root, [path], canonical_closeout_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            session_binding_verified=True,
        )
        return path
    candidate = _json(root / f"artifacts/runtime/closeout_candidates/{SOURCE_SID}/001.json", {
        "session_id": SOURCE_SID, "task_intent": "Inspect state",
        "work_summary": "Checkpoint recorded", "artifacts_referenced": [],
    })
    identity = {"relative_path": candidate.relative_to(root).as_posix(),
                "sha256": hashlib.sha256(candidate.read_bytes()).hexdigest()}
    _json(root / "artifacts/runtime/shared-closeout/owner.json", {
        "schema_version": "1.0", "consumer_root": str(root), "session_id": SOURCE_SID,
        "generation": 1, "state": "OWNED", "hold_reason": None, "candidate_identity": identity,
    })
    _json(root / f"artifacts/runtime/session-checkpoints/{SOURCE_SID}.json", {
        "session_id": SOURCE_SID, "provider": "claude", "consumer_root": str(root),
        "exited_at": NOW.isoformat(), "candidate": identity,
    })
    return candidate


def _main(monkeypatch, capsys, payload, *args):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = lifecycle.main(list(args))
    return code, json.loads(capsys.readouterr().out)


def _success(result):
    assert result["ok"] is True
    assert result["continue"] is True
    assert result["session_envelope_binding"] == "root_bound"
    assert CURRENT_SID in result["additionalContext"]


def test_vscode_resume_delivers_updated_plan_and_preserves_session(consumer, monkeypatch, capsys):
    payload = _payload(consumer, "vscode")
    plan = consumer / "PLAN.md"
    plan.write_text("# Previous plan\nOUTDATED PLAN MARKER", encoding="utf-8")
    args = ("--event-type", "session_start", "--surface", "auto")
    code, started = _main(monkeypatch, capsys, {**payload, "source": "new"}, *args,
                          "--enable-memory-delivery")
    assert code == 0
    assert "OUTDATED PLAN MARKER" not in started["additionalContext"]
    envelope = Path(started["session_envelope_path"])
    before = envelope.read_bytes()
    plan.write_text("# 現行計畫 🧪\nNEW PLAN MARKER\n" + "x" * 700 + "END MARKER", encoding="utf-8")

    code, resumed = _main(monkeypatch, capsys, {**payload, "source": "resume"}, *args,
                          "--enable-memory-delivery")

    assert code == 0
    assert resumed["status"] == "session_envelope_preserved"
    context = resumed["additionalContext"].removeprefix(started["additionalContext"] + "\n\n")
    assert context.startswith("Current PLAN.md excerpt:\n# 現行計畫 🧪\nNEW PLAN MARKER")
    assert len(context) <= 600 and "END MARKER" not in context
    assert envelope.read_bytes() == before

    plan.unlink()
    code, no_plan = _main(monkeypatch, capsys, {**payload, "source": "resume"}, *args,
                          "--enable-memory-delivery")
    assert code == 0 and no_plan["additionalContext"] == started["additionalContext"]


@pytest.mark.parametrize("env_value", [None, "0", "true"])
def test_default_off_preserves_complete_output_and_skips_imports(
    consumer, surface, monkeypatch, capsys, env_value,
):
    payload = _payload(consumer, surface)
    _source(consumer)
    lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    baseline = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        assert name != "runtime_hooks.core.memory_delivery", "Disabled delivery imported its optional core"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    if env_value is not None:
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", env_value)
    code, result = _main(monkeypatch, capsys, payload, "--event-type", "session_start", "--surface", surface)
    assert code == 0
    assert result == baseline
    assert "memory_delivery" not in result
    assert "[WORKING_STATE_DATA]" not in result["additionalContext"]


@pytest.mark.parametrize("kind", ["canonical", "r2"])
@pytest.mark.parametrize("activation", ["flag", "env", "worktree"])
@pytest.mark.parametrize("selector", ["explicit", "auto"])
def test_opt_in_delivers_previous_verified_source_preserving_existing_context(
    consumer, surface, monkeypatch, capsys, kind, activation, selector,
):
    payload = _payload(consumer, surface)
    source = _source(consumer, kind)
    baseline = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    original_format = memory_delivery.format_platform_envelope
    formatter = Mock(wraps=original_format)
    monkeypatch.setattr(memory_delivery, "format_platform_envelope", formatter)
    args = ["--event-type", "session_start", "--surface", "auto" if selector == "auto" else surface]
    if activation == "env":
        monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    elif activation == "worktree":
        from runtime_hooks.core._bound_session_start import MEMORY_DELIVERY_OPT_IN, memory_delivery_opt_in_path

        memory_delivery_opt_in_path(consumer, surface).write_bytes(MEMORY_DELIVERY_OPT_IN)
    else:
        args.append("--enable-memory-delivery")
    code, result = _main(monkeypatch, capsys, payload, *args)
    assert code == 0
    _success(result)
    assert result["surface"] == surface
    context = result["additionalContext"]
    assert context.startswith(baseline["additionalContext"] + "\n\n[WORKING_STATE_DATA]\n")
    assert f"source_sha256: {hashlib.sha256(source.read_bytes()).hexdigest()}" in context
    audit = result["memory_delivery"]
    assert audit["inject"] is True and audit["reason"] == "verified"
    assert audit["source"] == ("r2_checkpoint" if kind == "r2" else "canonical_closeout")
    assert audit["self_cost"]["fallback_to_original_read"] is False
    assert audit["self_cost"]["payload_chars"] <= 600
    assert formatter.call_args.args[1] == ("vscode_copilot" if surface == "vscode" else "copilot_cli")


@pytest.mark.parametrize("failure,reason", [
    ("stale", "stale_source"), ("expired", "stale_source"),
    ("wrong_workspace", "workspace_mismatch"), ("corrupted", "malformed_json"),
    ("invalid", "unverified_closeout"), ("missing", "missing_source"),
])
def test_untrusted_or_absent_memory_keeps_original_read_flow(consumer, surface, failure, reason):
    payload = _payload(consumer, surface)
    if failure != "missing":
        source = _source(consumer, "r2" if failure == "wrong_workspace" else "canonical")
        if failure == "stale":
            timestamp = (NOW - timedelta(days=31)).timestamp()
            os.utime(source, (timestamp, timestamp))
        elif failure in {"expired", "invalid"}:
            data = json.loads(source.read_text(encoding="utf-8"))
            data.update({"closed_at": (NOW - timedelta(days=31)).isoformat()}
                        if failure == "expired" else {"closeout_status": "invalid"})
            _json(source, data)
        elif failure == "wrong_workspace":
            checkpoint = consumer / f"artifacts/runtime/session-checkpoints/{SOURCE_SID}.json"
            data = json.loads(checkpoint.read_text(encoding="utf-8"))
            _json(checkpoint, {**data, "consumer_root": str(consumer.parent)})
        elif failure == "corrupted":
            source.write_text("{corrupt", encoding="utf-8")
    baseline = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    result = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface,
                                           enable_memory_delivery=True)
    _success(result)
    assert result["additionalContext"] == baseline["additionalContext"]
    assert result["memory_delivery"]["inject"] is False
    assert result["memory_delivery"]["reason"] == reason
    assert result["memory_delivery"]["self_cost"]["fallback_to_original_read"] is True


@pytest.mark.parametrize("event,dry_run", [("session_end", False), ("agent_stop", False),
                                          ("session_start", True)])
def test_other_events_and_dry_run_never_run_delivery(consumer, surface, monkeypatch, capsys, event, dry_run):
    payload = _payload(consumer, surface, event)
    args = ["--event-type", event, "--surface", surface]
    if dry_run:
        args.append("--dry-run")
    baseline_code, baseline = _main(monkeypatch, capsys, payload, *args)
    monkeypatch.setenv("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY", "1")
    builder = Mock(side_effect=AssertionError("Delivery must not run"))
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", builder)
    code, result = _main(monkeypatch, capsys, payload, *args, "--enable-memory-delivery")
    builder.assert_not_called()
    assert "memory_delivery" not in result
    assert result["continue"] is True
    # Preserve existing errors too: CLI agent_stop is unsupported, and an
    # unbound session_end has no identity with which to close out.
    assert code == baseline_code
    assert result == baseline


def test_unexpected_delivery_error_does_not_fail_identity_or_exit(consumer, surface, monkeypatch, capsys):
    payload = _payload(consumer, surface)
    baseline = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", Mock(side_effect=RuntimeError("boom")))
    code, result = _main(monkeypatch, capsys, payload, "--event-type", "session_start", "--surface", surface,
                         "--enable-memory-delivery")
    assert code == 0
    _success(result)
    assert result["additionalContext"] == baseline["additionalContext"]
    assert result["memory_delivery"] == {
        "inject": False, "reason": "unexpected_error:RuntimeError", "source": None, "self_cost": {},
    }


def test_identity_failure_never_imports_delivery(consumer, surface, monkeypatch, capsys):
    payload = _payload(consumer, surface)
    original_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        assert name != "runtime_hooks.core.memory_delivery", "Delivery ran before identity binding"
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    monkeypatch.setattr(lifecycle, "_write_session_envelope", Mock(side_effect=ValueError("identity refused")))
    code, result = _main(monkeypatch, capsys, payload, "--event-type", "session_start", "--surface", surface,
                         "--enable-memory-delivery")
    assert code == 1 and result["ok"] is False
    assert result["error"] == "identity refused"
    assert "memory_delivery" not in result


@pytest.mark.parametrize("budget", [0, 1, 900])
def test_custom_budget_is_forwarded_and_fail_closed(consumer, surface, monkeypatch, capsys, budget):
    payload = _payload(consumer, surface)
    _source(consumer)
    builder = Mock(wraps=memory_delivery.build_memory_delivery)
    monkeypatch.setattr(memory_delivery, "build_memory_delivery", builder)
    code, result = _main(monkeypatch, capsys, payload, "--event-type", "session_start", "--surface", surface,
                         "--enable-memory-delivery", "--memory-delivery-max-chars", str(budget))
    assert code == 0
    _success(result)
    builder.assert_called_once_with(consumer, session_id=None, max_chars=budget)
    assert result["memory_delivery"]["inject"] is (budget == 900)
    if budget < 900:
        assert result["memory_delivery"]["reason"] == ("invalid_configuration" if budget == 0
                                                       else "payload_budget_exceeded")


def test_empty_context_envelope_is_not_injected(consumer, surface, monkeypatch):
    payload = _payload(consumer, surface)
    _source(consumer)
    baseline = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface)
    monkeypatch.setattr(memory_delivery, "format_platform_envelope", lambda *_args: {"continue": True})
    result = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface,
                                           enable_memory_delivery=True)
    _success(result)
    assert result["additionalContext"] == baseline["additionalContext"]
    assert result["memory_delivery"]["inject"] is False
    assert result["memory_delivery"]["reason"] == "empty_envelope"


def test_delivery_sets_context_when_no_existing_note(consumer, surface, monkeypatch):
    payload = _payload(consumer, surface)
    _source(consumer)
    monkeypatch.setattr(lifecycle, "_session_id_context", lambda *_args, **_kwargs: {})
    result = lifecycle.run_lifecycle_event(payload, event_type="session_start", surface=surface,
                                           enable_memory_delivery=True)
    assert result["ok"] is True and result["continue"] is True
    assert result["additionalContext"].startswith("[WORKING_STATE_DATA]\n")
    assert result["memory_delivery"]["inject"] is True


def test_optional_import_failure_preserves_success(consumer, surface, monkeypatch, capsys):
    payload = _payload(consumer, surface)
    original_import = builtins.__import__

    def unavailable_import(name, *args, **kwargs):
        if name == "runtime_hooks.core.memory_delivery":
            raise ModuleNotFoundError("Optional module unavailable")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", unavailable_import)
    code, result = _main(monkeypatch, capsys, payload, "--event-type", "session_start", "--surface", surface,
                         "--enable-memory-delivery")
    assert code == 0
    _success(result)
    assert result["memory_delivery"] == {
        "inject": False, "reason": "unexpected_error:ModuleNotFoundError", "source": None, "self_cost": {},
    }
