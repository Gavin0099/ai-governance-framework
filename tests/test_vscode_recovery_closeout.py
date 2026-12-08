"""Protected recovery of the OWNED generation left by VS Code shutdown."""
import json
import inspect
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from governance_tools import session_closeout_entry as entry
from governance_tools import session_end_hook as hook
from governance_tools import shared_closeout_ownership as own
from governance_tools.evaluation_summary import build_summary
from governance_tools.vscode_recovery_closeout import main, recover
from tests.test_copilot_vscode_stop_closeout import (  # noqa: F401 - fixtures
    copilot_home, formal_prepare, runtime_bytes, start_vscode, transcript,
)
from tests.test_prepare_stop_framework_binding import (  # noqa: F401 - fixtures
    SUBMODULE, _env, _git, consumer_repo, framework_versions,
)
from tests.test_shared_closeout_ownership import (  # noqa: F401 - fixture
    owner, prepare, repo, sha,
)
from tests.test_prepare_closeout_candidate import VSCODE_COPILOT_GIT_ENV


SID = "vscode-timeout-a"
MODE = "protected_recovery_after_session_end_timeout"
RUNTIME = Path("artifacts/runtime")
OWNER = Path(own.AREA) / "owner.json"
CANONICAL = RUNTIME / "closeouts" / f"{SID}.json"
COMPLETION = RUNTIME / "closeout-completions" / f"{SID}.json"
ENVELOPE = RUNTIME / "sessions" / SID / "session-envelope.json"
TRIGGERS = RUNTIME / "closeout-trigger-evidence.ndjson"


def read_json(path):
    return json.loads(path.read_bytes())


def allow_closeout_gate(root):
    test_report = root / RUNTIME / "test-results/latest.json"
    test_report.parent.mkdir(parents=True)
    test_report.write_text('{"failure_disposition": null}\n', encoding="utf-8")


def snapshot(root):
    return {
        **runtime_bytes(root),
        **{p.relative_to(root).as_posix(): p.read_bytes()
           for p in (root / "memory").rglob("*") if p.is_file()},
    }


def invoke(root, sid=SID, *args):
    return subprocess.run(
        [sys.executable, "-B", "-m", "governance_tools.vscode_recovery_closeout",
         "--repo", str(root), "--session-id", sid, "--json", *args],
        cwd=root / SUBMODULE, env=_env(), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )


def test_recovery_isolates_all_real_git_children(repo, monkeypatch):
    prepare(repo, SID, session_start=start_vscode)
    allow_closeout_gate(repo)
    for key in tuple(os.environ):
        if key.upper().startswith("GIT_"):
            monkeypatch.delenv(key)
    for key, value in VSCODE_COPILOT_GIT_ENV.items():
        monkeypatch.setenv(key, value)
    calls = []
    real_run = subprocess.run

    def observe(command, **kwargs):
        if command and command[0] == "git":
            callers = {Path(frame.filename).name for frame in inspect.stack()}
            calls.append((list(command), dict(kwargs.get("env", os.environ)), callers))
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", observe)
    result = recover(repo, SID)
    assert result["status"] == "released"
    assert calls and all(not any(k.upper().startswith("GIT_") for k in env)
                         for _, env, _ in calls)
    assert any("check-ignore" in args for args, _, _ in calls)
    assert any("session_end_hook.py" in callers and "HEAD" in args for args, _, callers in calls)
    assert any("memory_provenance.py" in callers for _, _, callers in calls)


def test_recovery_rejects_unsafe_git_override_without_writes(repo, monkeypatch):
    prepare(repo, SID, session_start=start_vscode)
    before = snapshot(repo)
    monkeypatch.setenv("GIT_DIR", str(repo / ".git"))
    with pytest.raises(ValueError, match="Git environment overrides unsupported"):
        recover(repo, SID)
    assert snapshot(repo) == before
    assert owner(repo)["state"] == "OWNED"


def test_post_timeout_recovery_with_formal_prepare_and_no_native_transcript(consumer_repo):
    root = consumer_repo
    start_vscode(root, SID)
    native_transcript = transcript(root, SID)
    assert read_json(root / ENVELOPE)["transcript_path"] == str(native_transcript.resolve())
    allow_closeout_gate(root)
    for expected_generation in (1, 2):
        prep = formal_prepare(root, SID)
        assert prep.returncode == 0, prep.stdout + prep.stderr
        assert json.loads(prep.stdout)["generation"] == expected_generation
    prepared = owner(root)
    assert prepared["state"] == "OWNED"
    candidate = read_json(root / prepared["candidate_identity"]["relative_path"])
    assert candidate["framework_binding"]["relative_path"] == SUBMODULE

    # G11: the SDK aborts its SessionEnd callback without a governance write,
    # then removes the native transcript. No lifecycle event is replayed here.
    before_shutdown = snapshot(root)
    native_transcript.unlink()
    (native_transcript.parent / "workspace.yaml").unlink()
    assert snapshot(root) == before_shutdown
    assert not (root / CANONICAL).exists() and not (root / COMPLETION).exists()

    # Another identity-only session can exist in the same worktree.
    start_vscode(root, "other-vscode-session")
    sessions = {p: p.read_bytes() for p in (root / RUNTIME / "sessions").rglob("*") if p.is_file()}
    completed = invoke(root)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = json.loads(completed.stdout)
    assert result["status"] == "released" and result["closeout_status"] == "valid"
    assert result["closeout_mode"] == MODE and result["generation"] == 2
    assert result["closeout_session_id_source"] == "explicit_recovery"
    canonical = read_json(root / CANONICAL)
    assert canonical["session_id"] == SID and canonical["closeout_status"] == "valid"
    assert canonical["work_summary"] == candidate["work_summary"]
    assert read_json(root / COMPLETION)["canonical_closeout_sha256"] == sha((root / CANONICAL).read_bytes())

    receipt_path = Path(result["closeout_receipt_artifact"])
    receipt = read_json(receipt_path)
    own._receipt_schema(receipt)
    with pytest.raises(own.OwnershipError, match="receipt schema invalid"):
        own._receipt_schema({**receipt, "trigger_mode": "native_hook"})
    unlabelled = {key: value for key, value in receipt.items() if key != "closeout_mode"}
    for trigger_mode in ("native_hook", "wrapper"):
        with pytest.raises(own.OwnershipError, match="receipt schema invalid"):
            own._receipt_schema({**unlabelled, "trigger_mode": trigger_mode})
    assert receipt["hook_outcome"] == result["hook_outcome"] == {
        "ok": True, "gate_blocked": False, "errors": [],
    }
    assert receipt["trigger_mode"] == "wrapper" and receipt["closeout_mode"] == MODE
    assert receipt["sample_origin"] == "unknown" and receipt["session_id"] == SID
    assert receipt["linked_head_commit"] == _git(root, "rev-parse", "HEAD")
    binding = receipt["r2_binding"]
    assert binding["candidate_identity"] == prepared["candidate_identity"]
    assert binding["expected_text_digest"] == prepared["text_digest"]
    assert binding["generation"] == 2 and binding["consumer_root"] == str(root)
    receipt_sha = sha(receipt_path.read_bytes())
    assert owner(root)["state"] == "RELEASED" and owner(root)["receipt_sha256"] == receipt_sha
    assert read_json(root / own.AREA / "releases/2.json") == {
        **binding, "state": "RELEASED", "receipt_sha256": receipt_sha,
    }
    assert sorted(p.name for p in (root / own.AREA / "releases").iterdir()) == ["2.json"]
    trigger = read_json(root / TRIGGERS)
    assert trigger["closeout_mode"] == MODE and trigger["trigger_mode"] == "wrapper"
    assert trigger["session_id"] == SID and trigger["exit_code"] == 0
    assert {p: p.read_bytes() for p in (root / RUNTIME / "sessions").rglob("*") if p.is_file()} == sessions
    assert not native_transcript.exists()

    baseline = snapshot(root)
    mtimes = {root / CANONICAL: (root / CANONICAL).stat().st_mtime_ns,
              receipt_path: receipt_path.stat().st_mtime_ns}
    replay = invoke(root, SID, "--generation", "2")
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert json.loads(replay.stdout)["status"] == "already_released"
    assert snapshot(root) == baseline
    assert {p: p.stat().st_mtime_ns for p in mtimes} == mtimes


def test_unprepared_session_does_not_create_r2_state(repo):
    start_vscode(repo, SID)
    before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match="INVALID_OWNER"):
        recover(repo, SID)
    assert snapshot(repo) == before


@pytest.mark.parametrize(("case", "error"), [
    ("wrong_session", "OWNER_CONFLICT"),
    ("wrong_generation", "GENERATION_MISMATCH"),
    ("tampered_candidate", "PAYLOAD_MISMATCH"),
    ("foreign_candidate_session", "session_candidate_mismatch"),
    ("tampered_shared_text", "PAYLOAD_MISMATCH"),
    ("unverified_tool_claim", "canonical candidate qualification: inconsistent"),
    ("unexpected_session_file", "SESSION_DIR_UNEXPECTED_FILE"),
    ("transcript_present", "RECOVERY_TRANSCRIPT_PRESENT"),
    ("transcript_unbound", "RECOVERY_TRANSCRIPT_UNBOUND"),
])
def test_recovery_refusals_preserve_owned_state(repo, case, error):
    prepare(repo, SID, session_start=start_vscode)
    prepared = owner(repo)
    requested_sid = SID
    generation = prepared["generation"]
    path = repo / prepared["candidate_identity"]["relative_path"]
    if case == "wrong_session":
        requested_sid = "other-vscode-session"
        start_vscode(repo, requested_sid)
    elif case == "wrong_generation":
        generation += 1
    elif case == "tampered_candidate":
        path.write_bytes(path.read_bytes() + b" ")
    elif case in {"foreign_candidate_session", "unverified_tool_claim"}:
        candidate = read_json(path)
        if case == "foreign_candidate_session":
            candidate["session_id"] = "other-vscode-session"
        else:
            candidate["tools_used"] = ["pytest"]
        path.write_bytes(json.dumps(candidate).encode())
        prepared["candidate_identity"]["sha256"] = sha(path.read_bytes())
        (repo / OWNER).write_bytes(json.dumps(prepared).encode())
    elif case == "tampered_shared_text":
        (repo / own.TEXT).write_bytes(b"changed")
    elif case == "unexpected_session_file":
        (repo / RUNTIME / "sessions" / SID / "transcript.jsonl").write_bytes(b"planted")
    elif case == "transcript_present":
        transcript(repo, SID)
    elif case == "transcript_unbound":
        envelope = read_json(repo / ENVELOPE)
        del envelope["transcript_path"]
        (repo / ENVELOPE).write_bytes(json.dumps(envelope).encode())
    before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match=error):
        recover(repo, requested_sid, generation=generation)
    assert snapshot(repo) == before and owner(repo)["state"] == "OWNED"


def test_recovery_uses_bound_transcript_even_when_copilot_home_changes(repo, tmp_path, monkeypatch):
    prepare(repo, SID, session_start=start_vscode)
    native_transcript = transcript(repo, SID)
    other_home = tmp_path / "alternate-copilot-home"
    other_home.mkdir()
    monkeypatch.setenv("COPILOT_HOME", str(other_home))
    before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match="RECOVERY_TRANSCRIPT_PRESENT"):
        recover(repo, SID)
    assert snapshot(repo) == before and owner(repo)["state"] == "OWNED"
    assert native_transcript.is_file()


@pytest.mark.parametrize("run", [entry.run, hook.run_session_end_hook])
def test_direct_recovery_requires_live_r2_lease(repo, run):
    prepare(repo, SID, session_start=start_vscode)
    before = snapshot(repo)
    for binding in (None, own.receipt_binding(owner(repo))):
        with pytest.raises(own.OwnershipError, match="reserved R2 binding"):
            run(repo, hook_session_id=SID, closeout_mode=MODE, r2_binding=binding)
    assert snapshot(repo) == before and owner(repo)["state"] == "OWNED"


@pytest.mark.parametrize(("case", "error"), [
    ("owned", "active R2 reservation"),
    ("generation", "GENERATION_MISMATCH"),
    ("binding_hash", "active R2 reservation"),
    ("changed_candidate", "PAYLOAD_MISMATCH"),
])
def test_direct_recovery_verifies_reserved_generation_and_candidate(repo, case, error):
    prepare(repo, SID, session_start=start_vscode)
    with own.execution_exclusion(repo, create=False) as lease:
        record = owner(repo) if case == "owned" else own.begin_closeout(lease, SID)
        binding = own.receipt_binding(record)
        if case == "generation":
            binding["generation"] += 1
        elif case == "binding_hash":
            binding["candidate_identity"]["sha256"] = "0" * 64
        elif case == "changed_candidate":
            candidate_path = repo / binding["candidate_identity"]["relative_path"]
            candidate_path.write_bytes(candidate_path.read_bytes() + b" ")
    before = snapshot(repo)
    with own.execution_exclusion(repo, create=False) as lease:
        with pytest.raises(own.OwnershipError, match=error):
            entry.run(repo, hook_session_id=SID, closeout_mode=MODE, r2_lease=lease, r2_binding=binding)
    assert snapshot(repo) == before


def test_copied_owner_cannot_recover_in_another_worktree(repo, tmp_path):
    prepare(repo, SID, session_start=start_vscode)
    foreign = tmp_path / "another-worktree"
    _git(repo, "worktree", "add", "--detach", str(foreign))
    foreign = foreign.resolve()
    (foreign / "AGENTS.md").touch()
    (foreign / "governance").mkdir()
    start_vscode(foreign, SID)
    shutil.copytree(repo / "artifacts", foreign / "artifacts", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("sessions"))
    foreign_before = snapshot(foreign)
    original_before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match="INVALID_OWNER"):
        recover(foreign, SID)
    assert snapshot(foreign) == foreign_before and snapshot(repo) == original_before


def test_recovery_lock_conflict_makes_no_writes(repo):
    prepare(repo, SID, session_start=start_vscode)
    before = snapshot(repo)
    with own.execution_exclusion(repo):
        with pytest.raises(own.OwnershipError, match="R2_BUSY"):
            recover(repo, SID)
    assert snapshot(repo) == before


def test_recovery_refuses_non_vscode_owner(repo):
    prepare(repo, SID)
    before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match="VSCODE_IDENTITY_NOT_ROOT_BOUND"):
        recover(repo, SID)
    assert snapshot(repo) == before


@pytest.mark.parametrize("failure", ["receipt_write", "canonical_changed"])
def test_recovery_does_not_release_before_verified_closeout_and_receipt(repo, monkeypatch, failure):
    prepare(repo, SID, session_start=start_vscode)
    allow_closeout_gate(repo)
    write_receipt = entry._write_closeout_receipt

    def interrupted_writer(*args, **kwargs):
        assert owner(repo)["state"] == "HOLD"
        assert (repo / CANONICAL).is_file() and (repo / COMPLETION).is_file()
        if failure == "receipt_write":
            raise OSError("receipt write interrupted")
        path = write_receipt(*args, **kwargs)
        (repo / CANONICAL).write_bytes(b"{}")
        return path

    monkeypatch.setattr(entry, "_write_closeout_receipt", interrupted_writer)
    error = "receipt write interrupted" if failure == "receipt_write" else "canonical_closeout_digest_mismatch"
    with pytest.raises((OSError, own.OwnershipError), match=error):
        recover(repo, SID)
    trigger = read_json(repo / TRIGGERS)
    assert trigger["session_id"] == SID and trigger["exit_code"] != 0
    assert trigger["failure_stage"] == ("receipt_write" if failure == "receipt_write" else "release")
    assert error in trigger["error"]
    assert owner(repo)["state"] == "HOLD"
    assert not (repo / own.AREA / "releases").exists()
    before = snapshot(repo)
    with pytest.raises(own.OwnershipError, match="prepared owner required"):
        recover(repo, SID)
    assert snapshot(repo) == before


def test_gate_blocked_recovery_is_neither_successful_nor_verified(repo, monkeypatch, capsys):
    prepare(repo, SID, session_start=start_vscode)
    monkeypatch.setattr("governance_tools.session_end_hook._ingest_transcript_for_closeout",
                        lambda *_: pytest.fail("recovery cannot use transcript auto-discovery"))
    exit_code = main(["--repo", str(repo), "--session-id", SID, "--json"])
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "gate_blocked" and result["ok"] is False
    assert result["exit_code"] == exit_code != 0
    receipt_path = Path(result["closeout_receipt_artifact"])
    receipt = read_json(receipt_path)
    own._receipt_schema(receipt)
    assert receipt["exit_code"] == exit_code
    assert result["hook_outcome"] == receipt["hook_outcome"]
    assert receipt["hook_outcome"]["gate_blocked"] is True
    with pytest.raises(own.OwnershipError, match="receipt schema invalid"):
        own._receipt_schema({**receipt, "exit_code": 0})
    assert build_summary(repo, days=1)["groups"][0]["counts"] == {
        "samples": 1, "verified": 0, "blocked": 1, "unproven": 0,
    }
    trigger = read_json(repo / TRIGGERS)
    assert trigger["session_id"] == SID and trigger["exit_code"] == exit_code
    assert trigger["failure_stage"] == "gate"
    assert owner(repo)["state"] == "HOLD"
    assert not (repo / own.AREA / "releases").exists()

    # The summary also reads pre-fix receipts without applying the new schema.
    legacy = {**receipt, "exit_code": 0}
    for candidate in (legacy, {key: value for key, value in legacy.items() if key != "closeout_mode"}):
        receipt_path.write_text(json.dumps(candidate), encoding="utf-8")
        assert build_summary(repo, days=1)["groups"][0]["counts"]["verified"] == 0
