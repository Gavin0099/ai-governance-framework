import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from governance_tools import r2_legacy_cutover as cutover
from governance_tools import shared_closeout_ownership as own
from runtime_hooks.adapters.codex.session_start import run as start


def test_fresh_framework_checkout_does_not_ship_legacy_shared_closeout_text():
    root = Path(__file__).resolve().parents[1]
    worktree = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=root, capture_output=True, text=True,
    )
    if worktree.returncode != 0 or worktree.stdout.strip() != "true":
        pytest.skip("framework root is not a Git work tree")
    path = "artifacts/session-closeout.txt"
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", path],
        cwd=root, capture_output=True,
    )
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "--", path],
        cwd=root, capture_output=True,
    )
    assert tracked.returncode == 1
    assert ignored.returncode == 1


@pytest.fixture
def repo(tmp_path):
    root = (tmp_path / "consumer").resolve()
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    start(dict(hook_event_name="SessionStart", source="startup", session_id="session-A", cwd=str(root)), root)
    return root


def legacy(repo):
    path = repo / own.TEXT
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"legacy\x00\xff\r\n"
    path.write_bytes(data)
    return path, data, hashlib.sha256(data).hexdigest()


def snapshot(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in (repo / "artifacts").rglob("*") if p.is_file()}


def test_inventory_archive_rollback_and_owner_acquisition(repo):
    path, data, sha = legacy(repo)
    identity = repo / "artifacts/runtime/sessions/session-A/session-envelope.json"
    identity_bytes = identity.read_bytes()
    candidate_data = b'{"session_id":"session-A"}'
    ci = {"relative_path": "artifacts/runtime/closeout_candidates/session-A/000001.json",
          "sha256": hashlib.sha256(candidate_data).hexdigest()}
    with own.execution_exclusion(repo) as lease:
        with pytest.raises(own.OwnershipError, match="AMBIGUOUS_LEGACY_STATE"):
            own.acquire_owner(lease, "session-A", ci, sha)
        # On Windows this is locked while the inventory runs.
        locked_report = cutover.classify_legacy_adoption_state(repo, "session-A")
        lock_item = next(e for e in locked_report["items"] if e["path"] == own.AREA + "/execution.lock")
        assert lock_item["classification"] == "execution_lock" and lock_item["sha256"] is None
    before = snapshot(repo)
    report = cutover.classify_legacy_adoption_state(repo, "session-A")
    assert snapshot(repo) == before
    item = next(e for e in report["items"] if e["path"] == own.TEXT)
    assert item["sha256"] == sha and item["classification"] == "initial_adoption_blocker"
    assert item["tracked"] is False
    assert next(e for e in report["items"] if e["path"] == identity.relative_to(repo).as_posix())["classification"] == "active_session_identity"
    manifest = cutover.archive_legacy_text(repo, "session-A", sha)
    assert not path.exists()
    assert (repo / manifest["archive_path"]).read_bytes() == data
    assert manifest["sha256"] == sha
    assert (repo / own.AREA / "execution.lock").is_file()
    assert identity.read_bytes() == identity_bytes
    assert json.loads((repo / cutover.ARCHIVE / manifest["cutover_id"] / "manifest.json").read_bytes()) == manifest
    with own.execution_exclusion(repo) as lease:
        own._initial(lease.root, "session-A")
    cutover.rollback_legacy_text(repo, manifest["cutover_id"], sha)
    assert path.read_bytes() == data
    assert hashlib.sha256(path.read_bytes()).hexdigest() == sha
    manifest = cutover.archive_legacy_text(repo, "session-A", sha)
    with own.execution_exclusion(repo) as lease:
        owner = own.acquire_owner(lease, "session-A", ci, sha)
        assert owner["state"] == "HOLD"
    assert not (repo / "artifacts/runtime/closeout-receipts").exists()
    with pytest.raises(own.OwnershipError, match="OWNER_CONFLICT"):
        cutover.rollback_legacy_text(repo, manifest["cutover_id"], sha)


def test_refuses_existing_owner_and_changed_hash(repo):
    path, data, sha = legacy(repo)
    with pytest.raises(own.OwnershipError, match="PAYLOAD_MISMATCH"):
        cutover.archive_legacy_text(repo, "session-A", "0" * 64)
    owner = repo / own.AREA / "owner.json"
    owner.parent.mkdir(parents=True, exist_ok=True)
    owner.write_text("{}")
    report = cutover.classify_legacy_adoption_state(repo, "session-A")
    assert next(e for e in report["items"] if e["path"] == own.AREA + "/owner.json")["classification"] == "existing_owner"
    with pytest.raises(own.OwnershipError, match="OWNER_CONFLICT"):
        cutover.archive_legacy_text(repo, "session-A", sha)
    assert path.read_bytes() == data


def test_rollback_refuses_occupied_target_and_tampered_archive(repo):
    path, data, sha = legacy(repo)
    manifest = cutover.archive_legacy_text(repo, "session-A", sha)
    path.write_bytes(b"replacement")
    with pytest.raises(own.OwnershipError, match="OWNER_CONFLICT"):
        cutover.rollback_legacy_text(repo, manifest["cutover_id"], sha)
    assert path.read_bytes() == b"replacement"
    path.unlink()
    archive = repo / manifest["archive_path"]
    archive.write_bytes(b"tampered")
    with pytest.raises(own.OwnershipError, match="PAYLOAD_MISMATCH"):
        cutover.rollback_legacy_text(repo, manifest["cutover_id"], sha)
    assert not path.exists() and archive.read_bytes() == b"tampered"


@pytest.mark.parametrize("relative", ["closeout_candidates/orphan/old.json", "shared-closeout/unexpected.json",
                                     "sessions/session-B/session-envelope.json"])
def test_rollback_refuses_post_cutover_activity(repo, relative):
    path, data, sha = legacy(repo)
    manifest = cutover.archive_legacy_text(repo, "session-A", sha)
    activity = repo / "artifacts/runtime" / relative
    activity.parent.mkdir(parents=True, exist_ok=True)
    activity.write_bytes(b"post-cutover activity")
    archive = repo / manifest["archive_path"]
    with pytest.raises(own.OwnershipError, match="AMBIGUOUS_LEGACY_STATE"):
        cutover.rollback_legacy_text(repo, manifest["cutover_id"], sha)
    assert not path.exists()
    assert activity.read_bytes() == b"post-cutover activity"
    assert archive.read_bytes() == data


def test_inventory_refuses_lock_hardlink_without_reading_it(repo, monkeypatch):
    with own.execution_exclusion(repo):
        pass
    lock = repo / own.AREA / "execution.lock"
    alias = repo / "artifacts/runtime/shared-closeout/lock-alias"
    try:
        os.link(lock, alias)
    except OSError:
        pytest.skip("hard links unavailable")
    with own.execution_exclusion(repo):
        original_read = Path.read_bytes

        def guarded_read(path):
            assert not os.path.samefile(path, lock), "lock bytes must never be read"
            return original_read(path)

        monkeypatch.setattr(Path, "read_bytes", guarded_read)
        with pytest.raises(own.OwnershipError, match="hard-link alias"):
            cutover.classify_legacy_adoption_state(repo, "session-A")
        assert lock.exists() and alias.exists()


@pytest.mark.parametrize("relative", [
    "closeout-receipts/alias.json", "closeout-completions/alias.json",
    "legacy-closeout-archive/nested/alias.json",
])
def test_runtime_lock_alias_rejected_before_helpers_read(repo, monkeypatch, relative):
    with own.execution_exclusion(repo):
        pass
    lock = repo / own.AREA / "execution.lock"
    alias = repo / "artifacts/runtime" / relative
    alias.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(lock, alias)
    except OSError:
        pytest.skip("hard links unavailable")
    # An earlier directory triggers receipt scanning before receipts are inventoried.
    trigger = repo / "artifacts/runtime/closeout_candidates/orphan/old.json"
    trigger.parent.mkdir(parents=True, exist_ok=True)
    trigger.write_text("{}")

    def no_receipt_reads(*args, **kwargs):
        pytest.fail("receipt helper ran before lock alias pre-check")

    original_read = Path.read_bytes

    def guarded_read(path):
        assert not os.path.samefile(path, lock), "lock bytes must never be read"
        return original_read(path)

    monkeypatch.setattr(own, "_receipt_sessions", no_receipt_reads)
    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    with own.execution_exclusion(repo):
        with pytest.raises(own.OwnershipError, match="hard-link alias"):
            cutover.classify_legacy_adoption_state(repo, "session-A")
    with pytest.raises(own.OwnershipError, match="hard-link alias"):
        cutover.rollback_legacy_text(repo, "a" * 32, "0" * 64)


def test_completed_history_and_receipt_are_preserved(repo):
    start(dict(hook_event_name="SessionStart", source="startup", session_id="session-B", cwd=str(repo)), repo)
    envelope = "artifacts/runtime/sessions/session-B/session-envelope.json"
    completion = repo / "artifacts/runtime/closeout-completions/session-B.json"
    completion.parent.mkdir(parents=True, exist_ok=True)
    completion.write_text(json.dumps({"session_id": "session-B", "required_artifacts": [envelope]}))
    closeout = repo / "artifacts/runtime/closeouts/session-B.json"
    closeout.parent.mkdir(parents=True, exist_ok=True)
    closeout.write_text('{"session_id":"session-B"}')
    receipt = repo / "artifacts/runtime/closeout-receipts/history.json"
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text('{"session_id":"session-B"}')
    path, data, sha = legacy(repo)
    before = {p: p.read_bytes() for p in (completion, closeout, receipt)}
    report = cutover.classify_legacy_adoption_state(repo, "session-A")
    for p in before:
        item = next(e for e in report["items"] if e["path"] == p.relative_to(repo).as_posix())
        assert item["classification"] == "completed_history"
        assert item["sha256"] == hashlib.sha256(before[p]).hexdigest()
    cutover.archive_legacy_text(repo, "session-A", sha)
    assert not path.exists() and data
    assert {p: p.read_bytes() for p in before} == before


def test_refuses_symlink_and_preserves_active_session(repo, tmp_path):
    path, data, sha = legacy(repo)
    outside = tmp_path / "outside"
    outside.write_bytes(data)
    path.unlink()
    try:
        path.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(own.OwnershipError):
        cutover.archive_legacy_text(repo, "session-A", sha)
    assert outside.read_bytes() == data


@pytest.mark.parametrize("relative", [
    "closeout_candidates/orphan/old.json", "closeout-requests/orphan/request.json",
    "closeout-completions/orphan.json", "closeouts/orphan.json", "candidates/orphan.json",
    "curated/orphan.json", "summaries/orphan.json", "verdicts/orphan.json", "traces/orphan.json",
    "sessions/session-A/unexpected.json", "shared-closeout/unexpected.json",
    "closeout-receipts/orphan.json",
])
def test_additional_runtime_blocker_is_never_removed(repo, relative):
    path, data, sha = legacy(repo)
    orphan = repo / "artifacts/runtime" / relative
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b'{"session_id":"orphan"}' if relative.startswith("closeout-receipts/") else b"evidence")
    report = cutover.classify_legacy_adoption_state(repo, "session-A")
    assert any(e["path"] == orphan.relative_to(repo).as_posix() and e["classification"] == "initial_adoption_blocker" for e in report["items"])
    with pytest.raises(own.OwnershipError, match="additional runtime blockers"):
        cutover.archive_legacy_text(repo, "session-A", sha)
    assert path.read_bytes() == data and orphan.exists()
