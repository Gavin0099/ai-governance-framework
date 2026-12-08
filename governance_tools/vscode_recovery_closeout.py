"""Explicitly recover a prepared VS Code closeout after its transcript is gone.

Run against the original consumer worktree after shutdown. An absent transcript
allows the recovery path; it does not independently establish why the host ended.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from governance_tools import session_closeout_entry as entry
from governance_tools import shared_closeout_ownership as ownership
from runtime_hooks.core._canonical_closeout import (
    assess_session_closeout_binding,
    build_canonical_closeout,
    read_session_envelope,
    validate_session_id,
)
from runtime_hooks.core._git_environment import isolated_git_environment


def _verify_prepared_candidate(lease: ownership.Lease, owner: dict) -> None:
    root = ownership._lease(lease)
    session_id = owner["session_id"]
    ownership._payloads(lease, owner)
    candidate = ownership._json(ownership._path(root, owner["candidate_identity"]["relative_path"]))
    binding = assess_session_closeout_binding(session_id, root, candidate)
    ownership._require(binding["status"] == "valid", "PAYLOAD_MISMATCH", binding["status"])
    canonical_path = ownership._path(root, f"artifacts/runtime/closeouts/{session_id}.json")
    ownership._require(not canonical_path.exists(), "RELEASE_PROOF_INVALID", "canonical closeout already exists")

    # Use canonical qualification without any transcript-derived tool signals.
    references = candidate.get("artifacts_referenced")
    if not isinstance(references, list):
        references = []
    existing_artifacts = frozenset(
        name for name in references
        if isinstance(name, str) and name and ownership._path(root, name).exists()
    )
    qualified = build_canonical_closeout(
        session_id=session_id, closed_at="", candidate_payload=candidate,
        existing_artifacts=existing_artifacts, runtime_signals=None,
    )
    ownership._require(qualified["closeout_status"] == "valid", "PAYLOAD_MISMATCH",
                       f"canonical candidate qualification: {qualified['closeout_status']}")


def recover(repo: Path | str, session_id: str, *, generation: int | None = None) -> dict[str, Any]:
    """Recover under the R2 lease, or raise on refusal or execution failure.

    An optional generation pins the caller's observed Prepare. Otherwise the
    current generation is selected under exclusion and pinned through release.
    A verified release of the matching owner is returned without writes.
    """
    isolated_git_environment()  # Reject redirects before any worktree or artifact access.
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            del os.environ[name]
    validate_session_id(session_id)
    root = entry._validate_explicit_project_root(str(repo))
    owner_path = ownership._path(root, f"{ownership.AREA}/owner.json")
    ownership._require(owner_path.is_file(), "INVALID_OWNER", "prepared owner required")
    with ownership.execution_exclusion(root, create=False) as lease:
        owner = ownership._matching(lease, session_id, generation)
        envelope_dir = ownership._path(root, f"artifacts/runtime/sessions/{session_id}")
        envelope = read_session_envelope(session_id, root) or {}
        ownership._require(envelope.get("provider") == "github-copilot-vscode"
                           and envelope.get("schema_version") == "1.1", "VSCODE_IDENTITY_NOT_ROOT_BOUND")
        ownership._require(all(path.name == "session-envelope.json" for path in envelope_dir.iterdir()),
                           "SESSION_DIR_UNEXPECTED_FILE", str(envelope_dir))
        generation = owner["generation"]
        if owner["state"] == "RELEASED":
            ownership._verify_release(lease, owner)
            receipt_path = ownership._path(root, ownership._receipt_relative(owner))
            receipt = ownership._json(receipt_path)
            return {"ok": True, "exit_code": 0, "status": "already_released", "session_id": session_id,
                    "generation": generation, "closeout_mode": receipt.get("closeout_mode"),
                    "closeout_receipt_artifact": str(receipt_path)}

        ownership._require(owner["state"] == "OWNED", "INVALID_OWNER", "prepared owner required")
        _verify_prepared_candidate(lease, owner)
        result = entry._run_protected_closeout_with_lease(
            lease, session_id=session_id, generation=generation, agent_id="copilot",
            trigger_mode="wrapper", entrypoint="governance_tools.vscode_recovery_closeout",
            closeout_mode=entry.VSCODE_RECOVERY_MODE,
        )
        exit_code = result["exit_code"]
        return {
            "ok": exit_code == 0, "exit_code": exit_code,
            "status": "gate_blocked" if exit_code else "released",
            **({"error": "closeout gate blocked"} if exit_code else {}),
            "session_id": session_id, "generation": generation,
            "closeout_mode": entry.VSCODE_RECOVERY_MODE,
            "closeout_status": result["closeout_status"],
            "closeout_session_id_source": result["closeout_session_id_source"],
            "hook_outcome": entry._capture_hook_outcome(result, session_id),
            "closeout_receipt_artifact": result["closeout_receipt_artifact"],
            "trigger_evidence_artifact": result["trigger_evidence_artifact"],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="Original consumer worktree root")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--generation", type=int, help="Pin an observed R2 Prepare generation")
    parser.add_argument("--json", action="store_true", help="Print a machine-readable result")
    args = parser.parse_args(argv)
    try:
        result = recover(args.repo, args.session_id, generation=args.generation)
    except Exception as exc:
        result = {"ok": False, "exit_code": 1, "status": "recovery_failed",
                  "session_id": args.session_id, "error": str(exc)}
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif result["ok"]:
        print(f"{result['status']}: {result['session_id']} generation {result['generation']}")
        print(f"Receipt: {result['closeout_receipt_artifact']}")
    else:
        print(f"Recovery failed: {result['error']}")
    return result["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
