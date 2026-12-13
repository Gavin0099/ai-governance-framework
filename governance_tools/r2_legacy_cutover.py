"""Inspect and explicitly archive the legacy shared closeout text before R2 adoption.

This uses R2's cooperative lock. It does not protect against uncooperative local
writers. Rollback is permitted only before an owner or replacement text exists.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

from governance_tools import shared_closeout_ownership as own
from runtime_hooks.core._git_environment import isolated_git_environment

ARCHIVE = "artifacts/runtime/legacy-closeout-archive"


def _root(root: Path) -> Path:
    return own._consumer_worktree_root(root)


def _tracked(root: Path, relative: str) -> bool:
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), "ls-files", "--error-unmatch", "--", relative],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=isolated_git_environment(),
        timeout=15,
    )
    if result.returncode not in (0, 1):
        raise own.OwnershipError("INVALID_OWNER", "git inventory failed")
    return result.returncode == 0


def _check_runtime_lock_aliases(root: Path) -> None:
    """Reject lock aliases before any runtime file content is read."""
    lock = own._path(root, own.AREA + "/execution.lock")
    if not lock.exists():
        return
    own._require(lock.is_file(), "INVALID_OWNER", "execution lock is not a file")
    runtime = own._path(root, "artifacts/runtime")

    def check(path: Path) -> None:
        own._require(not path.is_symlink(), "INVALID_OWNER", "symlink in runtime")
        if path.is_dir():
            for child in path.iterdir():
                check(child)
        else:
            own._require(path == lock or not os.path.samefile(path, lock),
                         "AMBIGUOUS_LEGACY_STATE", "execution lock hard-link alias in runtime")

    check(runtime)


def _files(root: Path, path: Path):
    """Walk without following links, including empty directories in inventory."""
    relative = path.relative_to(root).as_posix()
    own._path(root, relative)
    own._require(not path.is_symlink(), "INVALID_OWNER", "symlink in inventory")
    if relative == own.AREA + "/execution.lock":
        own._require(path.is_file(), "INVALID_OWNER", "execution lock is not a file")
        yield {"path": relative, "kind": "file", "sha256": None, "tracked": None}
        return
    lock = root / own.AREA / "execution.lock"
    if lock.exists() and path.is_file():
        own._require(not os.path.samefile(path, lock), "AMBIGUOUS_LEGACY_STATE",
                     "execution lock hard-link alias in inventory")
    if path.is_dir():
        yield {"path": relative, "kind": "directory", "sha256": None, "tracked": False}
        for child in sorted(path.iterdir()):
            yield from _files(root, child)
    else:
        own._require(path.is_file(), "INVALID_OWNER", "non-regular inventory entry")
        yield {"path": relative, "kind": "file", "sha256": own._digest(path),
               "tracked": _tracked(root, relative)}


def classify_legacy_adoption_state(consumer_root: Path, session_id: str) -> dict:
    """Read-only inventory; `_initial` itself determines the overall blocker result."""
    root = _root(consumer_root)
    own._require(bool(own._ID.fullmatch(session_id)), "INVALID_OWNER", "unsafe session")
    _check_runtime_lock_aliases(root)
    entries = []
    text = own._path(root, own.TEXT)
    if text.exists() or text.is_symlink():
        for item in _files(root, text):
            item["classification"] = "initial_adoption_blocker"
            entries.append(item)
    names = ("shared-closeout", "sessions", "closeout_candidates", "closeout-requests",
             "closeout-completions", "closeouts", "candidates", "curated", "summaries",
             "verdicts", "traces", "closeout-receipts")
    for name in names:
        parent = own._path(root, f"artifacts/runtime/{name}")
        if not parent.exists() and not parent.is_symlink():
            continue
        own._require(parent.is_dir() and not parent.is_symlink(), "INVALID_OWNER", "runtime directory")
        for child in sorted(parent.iterdir()):
            rel = child.relative_to(root).as_posix()
            own._path(root, rel)
            checked_items = list(_files(root, child))
            sid = child.name if name in {"sessions", "closeout_candidates", "closeout-requests"} else child.stem
            classification = "initial_adoption_blocker"
            if name == "shared-closeout" and child.name == "execution.lock":
                classification = "execution_lock"
            elif name == "shared-closeout" and child.name == "owner.json":
                classification = "existing_owner"
            elif name == "sessions" and child.is_dir():
                if not own._ID.fullmatch(sid):
                    classification = "initial_adoption_blocker"
                elif all(p.name == "session-envelope.json" for p in child.iterdir()):
                    classification = "active_session_identity"
                elif sid != session_id and own.read_session_envelope(sid, root) is not None and own._completion(root, sid):
                    classification = "completed_history"
            elif name not in {"shared-closeout", "sessions"}:
                receipts = own._path(root, "artifacts/runtime/closeout-receipts")
                receipt_sessions = own._receipt_sessions(root, receipts)
                if name == "closeout-receipts":
                    data = own._json(child)
                    sid = data.get("session_id")
                    finished = isinstance(sid, str) and bool(own._ID.fullmatch(sid)) and own._completion(root, sid)
                elif own._ID.fullmatch(sid):
                    finished = ((own.read_session_envelope(sid, root) is not None and own._completion(root, sid)) or
                                (name not in {"closeout_candidates", "closeout-requests"} and child.is_file()
                                 and child.suffix == ".json" and own._finished_without_candidate(root, sid, receipt_sessions)))
                else:
                    finished = False
                if finished:
                    classification = "completed_history"
            for item in checked_items:
                item["classification"] = classification
                entries.append(item)
    # _initial assumes the lock area exists; avoid creating it during inspection.
    # Its area check is equivalent when the directory does not yet exist.
    blocker = next((e for e in entries if e["classification"] in {
        "initial_adoption_blocker", "existing_owner"}), None)
    return {"consumer_root": str(root), "session_id": session_id,
            "initial_adoption_blocked": blocker is not None, "items": entries}


def archive_legacy_text(consumer_root: Path, session_id: str, expected_sha256: str) -> dict:
    """Archive only the precisely identified shared text; never remove lifecycle state."""
    own._require(bool(own._SHA.fullmatch(expected_sha256)), "PAYLOAD_MISMATCH", "expected SHA-256 required")
    with own.execution_exclusion(consumer_root) as lease:
        root = lease.root
        own._require(not own._path(root, own.AREA + "/owner.json").exists(), "OWNER_CONFLICT")
        report = classify_legacy_adoption_state(root, session_id)
        source = own._path(root, own.TEXT)
        own._require(source.is_file() and not source.is_symlink(), "AMBIGUOUS_LEGACY_STATE", "legacy text required")
        own._require(own._digest(source) == expected_sha256, "PAYLOAD_MISMATCH")
        own._require(not any(e["classification"] in {"initial_adoption_blocker", "existing_owner"}
                             and e["path"] != own.TEXT for e in report["items"]),
                     "AMBIGUOUS_LEGACY_STATE", "additional runtime blockers need separate resolution")
        cutover_id = uuid.uuid4().hex
        base = f"{ARCHIVE}/{cutover_id}"
        archive_rel = base + "/session-closeout.txt"
        archive = own._path(root, archive_rel)
        archive.parent.mkdir(parents=True, exist_ok=False)
        data = source.read_bytes()
        own._require(own.hashlib.sha256(data).hexdigest() == expected_sha256, "PAYLOAD_MISMATCH")
        with archive.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        own._require(own._digest(archive) == expected_sha256, "PAYLOAD_MISMATCH")
        manifest = {"version": 1, "consumer_root": str(root), "cutover_id": cutover_id,
                    "original_path": own.TEXT, "archive_path": archive_rel, "sha256": expected_sha256,
                    "session_id": session_id,
                    "runtime_inventory": [e for e in report["items"] if e["path"] not in
                                          {own.TEXT, own.AREA + "/execution.lock"}],
                    "tracked": _tracked(root, own.TEXT), "rollback": "restore original bytes only when owner and original path are absent"}
        manifest_path = own._path(root, base + "/manifest.json")
        with manifest_path.open("xb") as stream:
            stream.write(own._bytes(manifest))
            stream.flush()
            os.fsync(stream.fileno())
        own._require(own._json(manifest_path) == manifest and own._digest(source) == expected_sha256,
                     "PAYLOAD_MISMATCH")
        source.unlink()
        return manifest


def rollback_legacy_text(consumer_root: Path, cutover_id: str, expected_sha256: str) -> None:
    own._require(bool(re.fullmatch(r"[0-9a-f]{32}", cutover_id)), "INVALID_OWNER", "cutover id")
    own._require(bool(own._SHA.fullmatch(expected_sha256)), "PAYLOAD_MISMATCH")
    with own.execution_exclusion(consumer_root) as lease:
        root = lease.root
        own._require(not own._path(root, own.AREA + "/owner.json").exists(), "OWNER_CONFLICT")
        base = f"{ARCHIVE}/{cutover_id}"
        _check_runtime_lock_aliases(root)
        manifest = own._json(own._path(root, base + "/manifest.json"))
        own._require(manifest.get("version") == 1 and manifest.get("consumer_root") == str(root)
                     and manifest.get("cutover_id") == cutover_id and manifest.get("original_path") == own.TEXT
                     and manifest.get("archive_path") == base + "/session-closeout.txt"
                     and manifest.get("sha256") == expected_sha256, "PAYLOAD_MISMATCH", "manifest mismatch")
        source = own._path(root, manifest["archive_path"])
        target = own._path(root, own.TEXT)
        own._require(not target.exists() and not target.is_symlink(), "OWNER_CONFLICT", "original path occupied")
        session_id = manifest.get("session_id")
        inventory = manifest.get("runtime_inventory")
        own._require(isinstance(session_id, str) and bool(own._ID.fullmatch(session_id))
                     and isinstance(inventory, list), "AMBIGUOUS_LEGACY_STATE", "runtime baseline missing")
        report = classify_legacy_adoption_state(root, session_id)
        current = [e for e in report["items"] if e["path"] != own.AREA + "/execution.lock"]
        own._require(not report["initial_adoption_blocked"] and current == inventory,
                     "AMBIGUOUS_LEGACY_STATE", "runtime state changed after cutover")
        data = source.read_bytes()
        own._require(own.hashlib.sha256(data).hexdigest() == expected_sha256, "PAYLOAD_MISMATCH")
        with target.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        own._require(own._digest(target) == expected_sha256, "PAYLOAD_MISMATCH")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inspect", "archive", "rollback"))
    parser.add_argument("--consumer-root", type=Path, required=True)
    parser.add_argument("--session-id")
    parser.add_argument("--sha256")
    parser.add_argument("--cutover-id")
    args = parser.parse_args()
    try:
        if args.operation == "inspect":
            own._require(bool(args.session_id), "INVALID_OWNER", "session id required")
            result = classify_legacy_adoption_state(args.consumer_root, args.session_id)
        elif args.operation == "archive":
            own._require(bool(args.session_id and args.sha256), "INVALID_OWNER", "session id and SHA-256 required")
            result = archive_legacy_text(args.consumer_root, args.session_id, args.sha256)
        else:
            own._require(bool(args.cutover_id and args.sha256), "INVALID_OWNER", "cutover id and SHA-256 required")
            rollback_legacy_text(args.consumer_root, args.cutover_id, args.sha256)
            result = {"restored": True}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
