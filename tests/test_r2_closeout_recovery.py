"""Process exits at the direct R2 completion and release publication boundaries."""
from datetime import date
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from governance_tools import shared_closeout_ownership as r2
from governance_tools import session_end_hook as hook
from governance_tools.evaluation_summary import _final_status
from runtime_hooks.core import session_end as core
from tests import test_codex_closeout_consistency as codex
from tests.test_codex_closeout_consistency import root as codex_root
from tests.test_shared_closeout_ownership import (
    FRAMEWORK, inputs, invoke, owner, prepare, repo, sha, start_session, subprocess_code,
)


SESSION = "session-A"
COMPLETION = f"artifacts/runtime/closeout-completions/{SESSION}.json"
CANONICAL = f"artifacts/runtime/closeouts/{SESSION}.json"
PRE_COMPLETION = {"before-marker", "checkpoint"}
CRASH = """
import os
from pathlib import Path
import sys
from governance_tools import session_closeout_entry as entry
from governance_tools import shared_closeout_ownership as r2
from runtime_hooks.core import session_end as core

root, stage = Path(sys.argv[1]), sys.argv[2]
marker = root / 'artifacts/runtime/closeout-completions/session-A.json'
write_marker = core.write_closeout_completion_marker
replace = Path.replace
capture = entry._capture_hook_outcome
publish = r2._publish

def replace_and_exit(source, target):
    if stage == 'before-marker' and target == marker:
        os._exit(73)
    return replace(source, target)

def marker_and_exit(*args, **kwargs):
    path = write_marker(*args, **kwargs)
    if stage == 'after-marker':
        os._exit(73)
    return path

def outcome_and_exit(*args):
    outcome = capture(*args)
    if stage == 'after-outcome':
        assert outcome is not None and marker.is_file()
        os._exit(73)
    return outcome

def publish_and_exit(lease, path, record, **kwargs):
    published = publish(lease, path, record, **kwargs)
    if ((stage == 'checkpoint' and '/receipt-checkpoints/' in path)
            or (stage == 'after-receipt' and '/closeout-receipts/' in path)
            or (stage == 'release-record' and '/releases/' in path)
            or (stage == 'released' and path.endswith('/owner.json') and record['state'] == 'RELEASED')):
        os._exit(73)
    return published

Path.replace = replace_and_exit
core.write_closeout_completion_marker = marker_and_exit
entry._capture_hook_outcome = outcome_and_exit
r2._publish = publish_and_exit
sys.argv = ['closeout', '--project-root', str(root), '--session-id', 'session-A',
            '--agent-id', 'codex', '--trigger-mode', 'synthetic_smoke', '--format', 'json', '--no-ledger-write']
raise SystemExit(entry.main())
"""


def prepare_closeout(repo, fail_mode="audit"):
    prepare(repo)
    (repo / "governance/gate_policy.yaml").write_text(
        f"fail_mode: {fail_mode}\n", encoding="utf-8",
    )
    (repo / "PLAN.md").write_text(
        f"> **Last Updated**: {date.today().isoformat()}\n"
        "> **Owner**: Fixture\n> **Freshness**: Sprint (7d)\n", encoding="utf-8",
    )


def interrupt(repo, stage="after-marker", *, blocked=False):
    prepare_closeout(repo, "strict" if blocked else "audit")
    crashed = subprocess_code(CRASH, repo, stage)
    assert crashed.returncode == 73, crashed.stdout + crashed.stderr
    return owner(repo)


def snapshot(root, folders=("artifacts", "memory")):
    return {p.relative_to(root): (p.read_bytes(), p.stat().st_mtime_ns)
            for folder in folders for p in (root / folder).rglob("*") if p.is_file()}


def run_recovery(repo, held, *, session_id=SESSION, generation=None, identity=None):
    command = [
        sys.executable, "-B", "-m", "governance_tools.shared_closeout_ownership",
        "recover-interruption", "--consumer-root", str(repo), "--session-id", session_id,
        "--generation", str(held["generation"] if generation is None else generation),
        "--receipt-identity", held["receipt_identity"] if identity is None else identity,
    ]
    completed = subprocess.run(command, cwd=FRAMEWORK, capture_output=True, text=True,
                               encoding="utf-8", timeout=45,
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    assert completed.returncode in (0, 1) and completed.stdout, completed.stderr
    return completed.returncode, json.loads(completed.stdout)


def acquire_next(repo, gen, *, expected_failure=False):
    start_session(repo, "session-B")
    candidate, _, text = inputs(repo, "session-B")
    with r2.execution_exclusion(repo) as lease:
        if expected_failure:
            with pytest.raises(r2.OwnershipError, match="OWNER_CONFLICT"):
                r2.acquire_owner(lease, "session-B", candidate, sha(text))
        else:
            assert r2.acquire_owner(lease, "session-B", candidate, sha(text))["generation"] == gen + 1


@pytest.mark.parametrize("stage", [
    "before-marker", "after-marker", "checkpoint", "after-outcome",
    "after-receipt", "release-record", "released",
])
def test_real_stop_exit_at_publication_boundary(repo, stage):
    held = interrupt(repo, stage)
    released = repo / r2.AREA / "releases"
    receipt = repo / r2._receipt_relative(held)
    original_receipt = receipt.read_bytes() if receipt.exists() else None
    memory = snapshot(repo, ("memory",))
    assert memory
    assert (repo / r2._checkpoint_relative(held)).is_file()
    assert (repo / COMPLETION).exists() == (stage not in PRE_COMPLETION)
    if stage in PRE_COMPLETION:
        before = snapshot(repo)
        for _ in range(2):
            code, report = run_recovery(repo, held)
            assert code == 1 and report["status"] == "HOLD"
            assert "completion marker not published" in report["error"]
        assert snapshot(repo) == before
        assert not receipt.exists() and not list(released.glob("*.json"))
        acquire_next(repo, held["generation"], expected_failure=True)
        return

    assert run_recovery(repo, held) == (
        0, {"status": "ALREADY_RELEASED" if stage == "released" else "RELEASED", "generation": 1},
    )
    if original_receipt is None:
        recovered = json.loads(receipt.read_bytes())
        assert recovered["entrypoint"] == "governance_tools.shared_closeout_ownership.recover-interruption"
        assert recovered["hook_outcome"] == {
            "ok": False, "gate_blocked": False, "errors": ["hook_outcome_unproven_after_interruption"],
        }
        assert _final_status(recovered) == "unproven"
        assert recovered["memory_eligibility_reason"] == "unknown_after_interruption"
        assert "memory_authority_guard_ran" not in recovered
        assert recovered["daily_memory_write_status"] in {"written", "already_present"}
        assert recovered["memory_write_claim_verified"] is True
    else:
        assert receipt.read_bytes() == original_receipt

    assert list(released.glob("*.json")) == [released / "1.json"]
    assert list(receipt.parent.glob("*.json")) == [receipt]
    assert json.loads((released / "1.json").read_bytes())["receipt_sha256"] == sha(receipt.read_bytes())
    after = snapshot(repo)
    assert run_recovery(repo, held) == (0, {"status": "ALREADY_RELEASED", "generation": 1})
    assert snapshot(repo) == after
    assert snapshot(repo, ("memory",)) == memory
    acquire_next(repo, held["generation"])


@pytest.mark.parametrize("failure", ["read", "write", "gate", "stderr"])
def test_sealing_failure_does_not_change_normal_closeout(repo, monkeypatch, capsys, failure):
    prepare_closeout(repo)

    def fail(*args, **kwargs):
        raise RuntimeError("sealing failed")

    if failure in {"read", "stderr"}:
        monkeypatch.setattr(r2, "_read_recovery_file", fail)
    elif failure == "write":
        publish = r2._publish

        def fail_checkpoint_write(lease, path, data, **kwargs):
            if "/receipt-checkpoints/" in path:
                fail()
            return publish(lease, path, data, **kwargs)

        monkeypatch.setattr(r2, "_publish", fail_checkpoint_write)
    else:
        evaluate_gate = hook.evaluate_gate

        def fail_pre_marker(*args):
            if not (repo / COMPLETION).is_file():
                fail()
            return evaluate_gate(*args)

        monkeypatch.setattr(hook, "evaluate_gate", fail_pre_marker)
    if failure == "stderr":
        write = sys.stderr.write

        def fail_seal_diagnostic(text):
            if "could not seal" in text:
                raise OSError("stderr is closed")
            return write(text)

        monkeypatch.setattr(sys.stderr, "write", fail_seal_diagnostic)

    assert invoke(repo, monkeypatch) == 0
    captured = capsys.readouterr()
    assert captured.err.splitlines().count(
        "[closeout] could not seal receipt checkpoint (RuntimeError)") == (failure != "stderr")
    result = json.loads(captured.out)
    receipt = json.loads(Path(result["closeout_receipt_artifact"]).read_bytes())
    assert receipt["hook_outcome"] == {"ok": True, "gate_blocked": False, "errors": []}
    assert owner(repo)["state"] == "RELEASED"
    assert "receipt_checkpoint_sha256" not in json.loads((repo / COMPLETION).read_bytes())


def test_normal_closeout_uses_gate_after_result_expires(repo, monkeypatch, capsys):
    prepare_closeout(repo, "permissive")
    latest = repo / hook._TEST_RESULT_ARTIFACT
    latest.parent.mkdir(parents=True, exist_ok=True)
    latest.write_text('{"failure_disposition": {"by_action": {"production_fix_required": 1}}}', encoding="utf-8")
    write_marker = core.write_closeout_completion_marker

    def expire_after_marker(*args, **kwargs):
        marker = write_marker(*args, **kwargs)
        os.utime(latest, (1, 1))
        return marker

    monkeypatch.setattr(core, "write_closeout_completion_marker", expire_after_marker)
    assert invoke(repo, monkeypatch) == 0
    result = json.loads(capsys.readouterr().out)
    released = owner(repo)
    checkpoint = json.loads((repo / r2._checkpoint_relative(released)).read_bytes())
    assert checkpoint["receipt"]["hook_outcome"]["gate_blocked"] is True
    assert result["gate_policy"]["artifact_state"] == "stale"
    assert result["gate_policy"]["blocked"] is False
    receipt = json.loads((repo / r2._receipt_relative(released)).read_bytes())
    assert receipt["hook_outcome"] == {"ok": True, "gate_blocked": False, "errors": []}
    assert run_recovery(repo, released) == (0, {"status": "ALREADY_RELEASED", "generation": 1})


def test_recovery_after_worktree_phase_summary_is_replaced(repo):
    held = interrupt(repo)
    summary = repo / "artifacts/governance/runtime_phase_summary.json"
    assert summary.is_file()
    summary.write_text('{"source": "another session"}', encoding="utf-8")
    assert run_recovery(repo, held) == (0, {"status": "RELEASED", "generation": 1})


def test_recovery_keeps_hold_when_the_phase_summary_is_missing(repo):
    # The next acquire requires every completion artifact, so releasing here would strand it.
    held = interrupt(repo)
    (repo / "artifacts/governance/runtime_phase_summary.json").unlink()
    code, result = run_recovery(repo, held)
    assert (code, result["status"]) == (1, "HOLD")
    assert owner(repo) == held


@pytest.mark.parametrize(("change", "reason"), [
    ("checkpoint", "receipt checkpoint digest"),
    ("session", "OWNER_CONFLICT"),
    ("generation", "GENERATION_MISMATCH"),
    ("identity", "exact interrupted reservation"),
    ("canonical", "completion or prepared payload digest"),
    ("artifact", "sealed artifact bytes changed"),
    ("nonregular", "regular evidence file required"),
    ("blocked", "RECOVERY_GATE_NOT_PASSED"),
    ("historical", "completion has no sealed checkpoint"),
    ("release", "conflicting release record"),
])
def test_invalid_recovery_is_read_only_and_keeps_hold(repo, change, reason):
    held = interrupt(repo, blocked=change == "blocked")
    options = {}
    if change == "checkpoint":
        path = repo / r2._checkpoint_relative(held)
        path.write_bytes(path.read_bytes() + b"\n")
    elif change == "session":
        options["session_id"] = "another-session"
    elif change == "generation":
        options["generation"] = held["generation"] + 1
    elif change == "identity":
        options["identity"] = r2.mint_receipt_identity()
    elif change == "canonical":
        path = repo / CANONICAL
        path.write_bytes(path.read_bytes() + b"\n")
    elif change in {"artifact", "nonregular"}:
        artifact = json.loads((repo / COMPLETION).read_bytes())["required_artifacts"][0]
        path = repo / artifact
        if change == "nonregular":
            path.unlink()
            path.mkdir()
        else:
            path.write_bytes(path.read_bytes() + b"\n")
    elif change == "historical":
        path = repo / COMPLETION
        marker = json.loads(path.read_bytes())
        del marker["receipt_checkpoint_sha256"]
        path.write_bytes(r2._bytes(marker))
        (repo / r2._checkpoint_relative(held)).unlink()
    elif change == "release":
        path = repo / r2.AREA / "releases/1.json"
        path.parent.mkdir()
        path.write_bytes(b"{}")
    before = snapshot(repo)
    code, report = run_recovery(repo, held, **options)
    assert code == 1 and report["status"] == "HOLD"
    assert reason in report["error"]
    assert snapshot(repo) == before
    assert owner(repo) == held and not (repo / r2._receipt_relative(held)).exists()


@pytest.mark.parametrize("historical", [False, True])
def test_blocked_published_receipt_uses_original_release_rules(repo, historical):
    held = interrupt(repo, "after-receipt", blocked=True)
    if historical:
        path = repo / COMPLETION
        marker = json.loads(path.read_bytes())
        del marker["receipt_checkpoint_sha256"]
        path.write_bytes(r2._bytes(marker))
        (repo / r2._checkpoint_relative(held)).unlink()
    args = (repo, SESSION, held["generation"], held["receipt_identity"])
    before = snapshot(repo)
    if historical:
        code, report = run_recovery(repo, held)
        assert code == 1 and "RECOVERY_SOURCE_MISSING" in report["error"]
        assert snapshot(repo) == before
        assert r2.reconcile_release(*args)["status"] == "RELEASED"
        code, report = run_recovery(repo, held)
        assert code == 1 and report["status"] == "RELEASED_PROOF_INVALID"
    else:
        text = repo / r2.TEXT
        original = text.read_bytes()
        text.write_bytes(original + b"\n")
        code, report = run_recovery(repo, held)
        assert code == 1 and report["status"] == "HOLD"
        assert "PAYLOAD_MISMATCH" in report["error"] and owner(repo) == held
        text.write_bytes(original)
        assert run_recovery(repo, held) == (0, {"status": "RELEASED", "generation": 1})
        assert run_recovery(repo, held) == (0, {"status": "ALREADY_RELEASED", "generation": 1})
    receipt = (repo / r2._receipt_relative(held)).relative_to(repo)
    assert snapshot(repo)[receipt] == before[receipt]
    assert r2.reconcile_release(*args)["status"] == "ALREADY_RELEASED"


def test_codex_recovery_after_receipt_digest_is_reserved(codex_root):
    root = codex_root
    codex.record(root)
    codex.prepare(root)
    crashed = codex.wrapper(root, prefix="""
import os
from governance_tools import shared_closeout_ownership as r2
from governance_tools.session_closeout_entry import main
publish = r2._publish
def crash(lease, relative, value, **kwargs):
    result = publish(lease, relative, value, **kwargs)
    if relative.endswith('/owner.json') and value['state'] == 'HOLD' and value['receipt_sha256']:
        os._exit(73)
    return result
r2._publish = crash
raise SystemExit(main())
""")
    assert crashed.returncode == 73, crashed.stdout + crashed.stderr
    held = owner(root)
    receipt = root / r2._receipt_relative(held)
    assert held["receipt_sha256"] and not receipt.exists()
    before = snapshot(root, ("memory",))
    args = (root, codex.SID, held["generation"], held["receipt_identity"])
    stopped_recovery = subprocess_code("""
import os
from pathlib import Path
import sys
from governance_tools import shared_closeout_ownership as r2
publish = r2._publish
def crash(lease, relative, data, **kwargs):
    path = publish(lease, relative, data, **kwargs)
    if '/closeout-receipts/' in relative:
        os._exit(73)
    return path
r2._publish = crash
r2.recover_interruption(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), sys.argv[4])
""", *args)
    assert stopped_recovery.returncode == 73, stopped_recovery.stdout + stopped_recovery.stderr
    assert owner(root) == held and receipt.is_file()
    published_bytes = receipt.read_bytes()
    with pytest.raises(r2.OwnershipError, match="recover-interruption required"):
        r2.reconcile_release(*args)
    assert r2.recover_interruption(*args)["status"] == "RELEASED"
    assert r2.recover_interruption(*args)["status"] == "ALREADY_RELEASED"
    assert receipt.read_bytes() == published_bytes
    published = json.loads(published_bytes)
    assert published["entrypoint"] == r2._RECOVERY_ENTRYPOINT
    assert published["linked_head_commit"] == codex.git(root, "rev-parse", "HEAD")
    assert owner(root)["receipt_sha256"] == sha(receipt.read_bytes()) != held["receipt_sha256"]
    assert snapshot(root, ("memory",)) == before
