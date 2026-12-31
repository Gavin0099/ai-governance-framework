#!/usr/bin/env python3
"""
session_closeout_entry.py — Agent-agnostic session closeout entrypoint.

This is the single canonical command that executes the governance closeout
pipeline. Every agent integration (Claude, Copilot, Gemini, ChatGPT) calls
this command — or instructs the user to call it manually. The agent adapter
layer decides *when* and *how* this gets triggered; this module defines *what*
happens.

Usage:
    python -m governance_tools.session_closeout_entry --project-root /abs/path/to/repo
    python -m governance_tools.session_closeout_entry --project-root /abs/path/to/repo --format json

`--project-root` is required and is never derived from the current directory.

Exit codes:
    0  closeout executed (pipeline ran, regardless of closeout content quality)
    1  pipeline failed to run (runtime error, not closeout content failure)
    2  CLI contract failure: argparse reports a missing required --project-root;
       a supplied but invalid root reports a ROOT_BINDING_FAILURE: stderr prefix

Closeout content quality (missing file, schema invalid, etc.) is reported in
the output but does NOT cause a non-zero exit. The pipeline ran; the verdict
records the quality gap. Failing on content quality would make the stop hook
itself unreliable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from governance_tools.session_end_hook import (
    _require_vscode_recovery_transcript_absent,
    format_human_result,
    run_session_end_hook,
)
from governance_tools import shared_closeout_ownership as ownership
from governance_tools.prepare_closeout_candidate import (
    PreparationError,
    framework_binding_identity,
    gate_policy_binding_identity,
)

_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1].resolve()
from governance_tools.memory_record import (
    WRITER_ID as MEMORY_WRITER_ID,
    daily_memory_contains_record_identity,
)
from runtime_hooks.core.session_end import resolve_ledger_write_allowed_from_no_write_flag
from runtime_hooks.core._git_environment import isolated_git_environment

ALLOWED_TRIGGER_MODES = {"native_hook", "manual_fallback", "wrapper", "synthetic_smoke", "unknown"}
CLOSEOUT_RECEIPT_SCHEMA_VERSION = "1.5"
VSCODE_RECOVERY_MODE = ownership.VSCODE_RECOVERY_MODE

# Runtime binding (schema 1.4+): receipts carry the detected runtime profile
# ids so evaluation can group evidence per runtime. Report-only; binding
# failure degrades to "unknown" and never blocks closeout.
RUNTIME_PROFILE_RELPATH = Path(".governance") / "runtime-profile.json"

# sample_origin is derived from the trigger context, never from agent
# self-report: synthetic smoke receipts must not count as natural tasks.
_SAMPLE_ORIGIN_BY_TRIGGER = {
    "native_hook": "natural_task",
    "manual_fallback": "natural_task",
    "wrapper": "natural_task",
    "synthetic_smoke": "synthetic",
}


def _load_runtime_binding(project_root: Path, session_id: str) -> "dict[str, str]":
    """Bind the receipt to the detected runtime profile, if one exists.

    Conservative rules: a missing or unreadable profile degrades to
    "unknown"; a profile whose session_id conflicts with the receipt's
    session_id is treated as stale (written by another session) and is not
    bound.
    """
    binding = {
        "runtime_profile_id": "unknown",
        "runtime_profile_coarse_id": "unknown",
        "runtime_detection_status": "unknown",
    }
    try:
        payload = json.loads(
            (project_root / RUNTIME_PROFILE_RELPATH).read_text(encoding="utf-8"))
        profile_sid = (payload.get("session_id") or {}).get("value") or ""
        if session_id and profile_sid and profile_sid != session_id:
            return binding
        fingerprint = payload.get("fingerprint") or {}
        binding["runtime_profile_id"] = str(fingerprint.get("full_id") or "unknown")
        binding["runtime_profile_coarse_id"] = str(fingerprint.get("coarse_id") or "unknown")
        status = payload.get("detection_status")
        if status in ("full", "partial", "none"):
            binding["runtime_detection_status"] = status
    except (OSError, ValueError, AttributeError):
        pass
    return binding


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_trigger_evidence(
    project_root: Path,
    *,
    agent_id: str,
    trigger_mode: str,
    entrypoint: str,
    exit_code: int,
    closeout_artifact_path: str | None,
    session_id: str | None,
    closeout_mode: str | None = None,
    failure_stage: str | None = None,
    error: str | None = None,
) -> Path:
    artifact_dir = project_root / "artifacts" / "runtime"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = artifact_dir / "closeout-trigger-evidence.ndjson"
    record = {
        "timestamp": _utc_now_iso(),
        "agent_id": agent_id,
        "trigger_mode": trigger_mode if trigger_mode in ALLOWED_TRIGGER_MODES else "unknown",
        "entrypoint": entrypoint,
        "session_id": session_id,
        "exit_code": exit_code,
        "closeout_artifact_path": closeout_artifact_path or "",
    }
    if closeout_mode is not None:
        record["closeout_mode"] = closeout_mode
    if failure_stage is not None:
        record["failure_stage"] = failure_stage
        record["error"] = error
    with evidence_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return evidence_path


def _checksum_of_path(path: Path | None) -> str:
    if path is None or not path.exists() or not path.is_file():
        return ""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _latest_receipt_checksum(project_root: Path) -> str:
    """Return checksum_of_cleaned_path from the most recent closeout receipt, or '' if none.

    Receipts are named closeout_receipt_<timestamp>.json and sort lexicographically by time.
    We walk in reverse to find the most recent non-empty checksum.
    """
    receipt_dir = project_root / "artifacts" / "runtime" / "closeout-receipts"
    if not receipt_dir.is_dir():
        return ""
    receipts = sorted(receipt_dir.glob("closeout_receipt_*.json"))
    for receipt_path in reversed(receipts):
        try:
            data = json.loads(receipt_path.read_text(encoding="utf-8"))
            cs = str(data.get("checksum_of_cleaned_path", ""))
            if cs:
                return cs
        except Exception:
            continue
    return ""

def _resolve_head_commit(project_root: Path) -> str:
    try:
        import subprocess
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "rev-parse", "HEAD"],
            cwd=str(project_root),
            capture_output=True,
            text=True,
            timeout=5,
            env=isolated_git_environment(),
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ""


def _verify_memory_write_claim(
    project_root: Path,
    *,
    write_status: str,
    daily_memory_path: str | None,
    record_identity: str | None,
    writer: str,
    write_error: str | None,
) -> tuple[bool, str]:
    """Verify the runtime writer outcome against its exact canonical record."""
    if writer != MEMORY_WRITER_ID:
        return False, "canonical_memory_writer_mismatch"
    if write_status == "skipped":
        if daily_memory_path or record_identity or write_error:
            return False, "skipped_outcome_must_not_claim_record"
        return True, "write_skipped_no_record_claim"
    if write_status == "failed":
        if daily_memory_path or record_identity:
            return False, "failed_outcome_must_not_claim_record"
        if not write_error:
            return False, "failed_outcome_missing_sanitized_error"
        return True, "writer_failure_reported"
    if write_status not in {"written", "already_present"}:
        return False, "unknown_memory_write_status"
    if write_error:
        return False, "successful_outcome_must_not_claim_error"
    if not daily_memory_path:
        return False, "daily_memory_path_missing"
    if not record_identity:
        return False, "daily_memory_record_identity_missing"

    repo_root = project_root.resolve()
    memory_root = (repo_root / "memory").resolve()
    daily_path = Path(daily_memory_path).resolve()
    try:
        daily_path.relative_to(memory_root)
    except ValueError:
        return False, "daily_memory_path_outside_repo_memory"
    if not daily_path.is_file():
        return False, "daily_memory_path_not_found"
    if not daily_memory_contains_record_identity(
        daily_path=daily_path,
        record_identity=record_identity,
    ):
        return False, "daily_memory_record_identity_not_found"
    return True, "daily_memory_record_identity_verified"


def _build_closeout_receipt(
    project_root: Path,
    *,
    agent_id: str,
    trigger_mode: str,
    entrypoint: str,
    exit_code: int,
    closeout_artifact_path: str | None,
    memory_eligibility_evaluated: bool,
    memory_write_required: bool,
    memory_write_performed: bool,
    memory_eligibility_reason: str,
    daily_memory_write_attempted: bool = False,
    daily_memory_write_status: str = "skipped",
    daily_memory_state_status: str = "not_required",
    daily_memory_path: str = "",
    daily_memory_record_identity: str = "",
    daily_memory_writer: str = MEMORY_WRITER_ID,
    daily_memory_write_error: str = "",
    session_id: str = "",
    # E1: memory write claim verification
    memory_write_claim_verified: bool = False,
    memory_write_claim_verification_reason: str = "",
    # E2: memory authority guard surface
    memory_authority_guard_ran: bool = False,
    memory_authority_scope: str = "",
    memory_authority_warning_codes: "list[str] | None" = None,
    memory_unbound_count: int = 0,
    # E2b: baseline-aggregated warning view (advisory; schema 1.3)
    memory_authority_baseline_id: str = "",
    memory_authority_new_since_baseline: int = 0,
    memory_authority_suppressed_by_baseline: int = 0,
    memory_authority_new_warning_codes: "list[str] | None" = None,
    # E3: memory workflow dispatch surface
    memory_workflow_dispatch_ran: bool = False,
    memory_workflow_status: str = "",
    memory_task_classification: str = "",
    memory_completion_claim_allowed: bool = False,
    memory_workflow_warning_codes: "list[str] | None" = None,
    memory_workflow_blocker_codes: "list[str] | None" = None,
    memory_workflow_guard_summary: "dict[str, Any] | None" = None,
    hook_outcome: "dict[str, Any] | None" = None,
    r2_lease: ownership.Lease | None = None,
    closeout_mode: str | None = None,
) -> dict:
    """Capture all dynamic receipt observations exactly once; do not publish."""
    closeout_path_obj = Path(closeout_artifact_path).resolve() if closeout_artifact_path else None
    linked_head = _resolve_head_commit(project_root)
    normalized_trigger = trigger_mode if trigger_mode in ALLOWED_TRIGGER_MODES else "unknown"
    receipt = {
        "schema_version": CLOSEOUT_RECEIPT_SCHEMA_VERSION,
        "timestamp": _utc_now_iso(),
        "session_id": session_id,
        "agent_id": agent_id,
        "trigger_mode": normalized_trigger,
        "entrypoint": entrypoint,
        "exit_code": exit_code,
        "linked_head_commit": linked_head,
        "closeout_artifact_path": str(closeout_path_obj) if closeout_path_obj else "",
        "checksum_of_cleaned_path": _checksum_of_path(closeout_path_obj),
        "memory_eligibility_evaluated": memory_eligibility_evaluated,
        "memory_write_required": memory_write_required,
        "memory_write_performed": memory_write_performed,
        "memory_eligibility_reason": memory_eligibility_reason,
        "daily_memory_write_attempted": daily_memory_write_attempted,
        "daily_memory_write_status": daily_memory_write_status,
        "daily_memory_state_status": daily_memory_state_status,
        "daily_memory_path": daily_memory_path,
        "daily_memory_record_identity": daily_memory_record_identity,
        "daily_memory_writer": daily_memory_writer,
        "daily_memory_write_error": daily_memory_write_error,
        "memory_write_claim_verified": memory_write_claim_verified,
        "memory_write_claim_verification_reason": memory_write_claim_verification_reason,
        "memory_authority_guard_ran": memory_authority_guard_ran,
        "memory_authority_scope": memory_authority_scope,
        "memory_authority_warning_codes": memory_authority_warning_codes if memory_authority_warning_codes is not None else [],
        "memory_unbound_count": memory_unbound_count,
        "memory_authority_baseline_id": memory_authority_baseline_id,
        "memory_authority_new_since_baseline": memory_authority_new_since_baseline,
        "memory_authority_suppressed_by_baseline": memory_authority_suppressed_by_baseline,
        "memory_authority_new_warning_codes": memory_authority_new_warning_codes if memory_authority_new_warning_codes is not None else [],
        "memory_workflow_dispatch_ran": memory_workflow_dispatch_ran,
        "memory_workflow_status": memory_workflow_status,
        "memory_task_classification": memory_task_classification,
        "memory_completion_claim_allowed": memory_completion_claim_allowed,
        "memory_workflow_warning_codes": memory_workflow_warning_codes if memory_workflow_warning_codes is not None else [],
        "memory_workflow_blocker_codes": memory_workflow_blocker_codes if memory_workflow_blocker_codes is not None else [],
        "memory_workflow_guard_summary": memory_workflow_guard_summary if memory_workflow_guard_summary is not None else {},
        **_load_runtime_binding(project_root, session_id),
        "sample_origin": _SAMPLE_ORIGIN_BY_TRIGGER.get(normalized_trigger, "unknown"),
    }
    if hook_outcome is not None:
        receipt["hook_outcome"] = {
            **hook_outcome, "errors": list(hook_outcome["errors"]),
        }
    if r2_lease is not None:
        owner = ownership._matching(r2_lease, session_id)
        receipt["r2_binding"] = ownership.receipt_binding(owner)
    if closeout_mode is not None:
        receipt["closeout_mode"] = closeout_mode
        receipt["sample_origin"] = "unknown"
    return receipt


def _write_closeout_receipt(project_root: Path, *, before_receipt_material=None, **kwargs) -> Path:
    receipt = _build_closeout_receipt(project_root, **kwargs)
    lease = kwargs.get("r2_lease")
    if lease is not None:
        ownership._receipt_schema(receipt)
        exact = ownership._bytes(receipt)
        if before_receipt_material is not None:
            detached = json.loads(exact)
            before_receipt_material(detached)
            ownership._require(ownership._bytes(detached) == exact,
                               "RELEASE_PROOF_INVALID", "receipt callback mutated material")
        path = ownership.publish_receipt(lease, receipt)
        ownership._require(path.read_bytes() == exact, "RELEASE_PROOF_INVALID", "receipt read-back")
        return path
    if before_receipt_material is not None:
        raise ValueError("receipt-material callback requires protected lease")
    artifact_dir = project_root / "artifacts" / "runtime" / "closeout-receipts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    receipt_path = artifact_dir / f"closeout_receipt_{ts}.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return receipt_path


def _extract_transcript_path_from_stop_payload(payload: dict[str, Any]) -> "Path | None":
    """Extract transcript_path from a Stop hook stdin payload.

    Tries common key names at top level and one level of nesting.
    Returns None if no usable path is found.
    """
    _PATH_KEYS = ("transcript_path", "transcript", "log_path", "session_log_path", "conversation_path")
    _NEST_KEYS = ("payload", "data", "context", "event")

    def _try_keys(d: dict) -> "Path | None":
        for k in _PATH_KEYS:
            v = d.get(k)
            if isinstance(v, str) and v.strip():
                return Path(v.strip())
        return None

    found = _try_keys(payload)
    if found is not None:
        return found
    for nk in _NEST_KEYS:
        nested = payload.get(nk)
        if isinstance(nested, dict):
            found = _try_keys(nested)
            if found is not None:
                return found
    return None


def run(
    project_root: Path | str,
    transcript_path: "Path | None" = None,
    hook_session_id: "str | None" = None,
    ledger_write_allowed: "bool | None" = None,
    *,
    closeout_mode: str | None = None,
    r2_lease: ownership.Lease | None = None,
    r2_binding: dict[str, Any] | None = None,
    before_completion=None,
) -> dict[str, Any]:
    """
    Execute the closeout pipeline for the given project root.

    This is the single callable entry point for all agent adapters.
    It delegates entirely to session_end_hook.run_session_end_hook, which
    handles: closeout file classification, memory snapshot, promotion policy,
    verdict and trace artifact emission.

    transcript_path: optional path to the session JSONL transcript (from Stop hook
    stdin payload).  When provided, tokens are ingested into the repo-local
    codeburn DB before compute_codeburn_token_summary runs, enabling
    scope=current_session in the token summary.

    hook_session_id: optional session_id from the Stop hook stdin payload.
    Used as a secondary stable ID source if .current-session-id is not present.

    The explicit root is validated again at this callable boundary even when a
    CLI caller already performed its preflight. This prevents a future direct
    importer from bypassing root validation. RootBindingError is raised before
    run_session_end_hook, so a rejected root cannot reach any writer.
    """
    project_root = _validate_explicit_project_root(str(project_root))
    recovery_options = {}
    if closeout_mode is not None:
        ownership._require(r2_lease is not None and r2_binding is not None,
                           "RELEASE_PROOF_INVALID", "protected recovery requires a reserved R2 binding")
        recovery_options.update(closeout_mode=closeout_mode, r2_lease=r2_lease, r2_binding=r2_binding)
    if before_completion is not None:
        recovery_options["before_completion"] = before_completion
    return run_session_end_hook(
        project_root=project_root,
        transcript_path=transcript_path,
        hook_session_id=hook_session_id,
        ledger_write_allowed=ledger_write_allowed,
        **recovery_options,
    )


def _evaluate_memory_eligibility(result: dict[str, Any]) -> tuple[bool, bool, str]:
    memory_closeout = result.get("memory_closeout") or {}
    memory_closeout_decision = str(
        memory_closeout.get("decision", "")
    ).strip().lower()
    gate_verdict = str(result.get("gate_verdict", "")).strip().upper()
    candidate_signals = memory_closeout.get("candidate_signals") or []
    required_reasons: list[str] = []

    if candidate_signals:
        required_reasons.append("memory_candidate_signals_detected")

    # governance / enforcement behavior changed into non-steady state.
    if gate_verdict in {"BLOCKED", "NON-GATE-FAILURE"}:
        required_reasons.append("governance_or_enforcement_behavior_changed")

    # unresolved next-step state.
    if memory_closeout_decision == "blocked" or (
        not memory_closeout_decision and not bool(result.get("promoted", False))
    ):
        required_reasons.append("unresolved_next_step_state")

    required = bool(required_reasons)
    reason = ",".join(required_reasons) if required_reasons else "no_eligibility_trigger"
    return True, required, reason


def _apply_stale_duplicate_guard(
    *,
    project_root: Path,
    closeout_artifact_path: str | None,
    memory_write_required: bool,
    memory_eligibility_reason: str,
) -> tuple[bool, str, bool]:
    if not closeout_artifact_path:
        return memory_write_required, memory_eligibility_reason, False
    current_checksum = _checksum_of_path(Path(closeout_artifact_path).resolve())
    previous_checksum = _latest_receipt_checksum(project_root)
    if not current_checksum or current_checksum != previous_checksum:
        return memory_write_required, memory_eligibility_reason, False
    stale_tag = "stale_duplicate_detected"
    if memory_eligibility_reason and memory_eligibility_reason != "no_eligibility_trigger":
        memory_eligibility_reason = f"{stale_tag},{memory_eligibility_reason}"
    else:
        memory_eligibility_reason = stale_tag
    return False, memory_eligibility_reason, True


_ROOT_FILE_MARKERS = ("AGENTS.md",)
_ROOT_DIRECTORY_MARKERS = ("governance",)


class RootBindingError(Exception):
    """An explicitly supplied project root is missing or unusable."""


def _validate_explicit_project_root(raw: str) -> Path:
    """Canonicalize and validate the explicitly supplied project root.

    The canonical artifact root is an explicit contract, not an ambient
    cwd-derived property (owner-ratified 2026-06-23, artifact-write-boundary).
    Nothing is derived here: no cwd fallback, no Git toplevel, no parent
    traversal. A root that cannot be validated fails closed before the first
    artifact, receipt or memory write.
    """
    candidate = Path(raw).expanduser()
    try:
        root = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RootBindingError(f"project root cannot be resolved: {raw}") from exc
    if not root.is_dir():
        raise RootBindingError(f"project root is not a directory: {root}")
    invalid_markers = [
        marker for marker in _ROOT_FILE_MARKERS if not (root / marker).is_file()
    ]
    invalid_markers.extend(
        marker
        for marker in _ROOT_DIRECTORY_MARKERS
        if not (root / marker).is_dir()
    )
    if invalid_markers:
        raise RootBindingError(
            "project root is missing governance markers or marker types are invalid "
            f"{invalid_markers}: {root}"
        )
    if not os.access(root, os.W_OK):
        raise RootBindingError(f"project root is not writable: {root}")
    return root


def _capture_hook_outcome(result: dict[str, Any], session_id: str) -> dict[str, Any] | None:
    """Capture the outer hook result, never infer success from derived signals.

    Missing/malformed outcomes stay absent rather than changing pipeline or R2
    behavior. The caller captures before downstream callbacks; no result is
    recomputed during receipt publication or recovery.
    """
    gate = result.get("gate_policy")
    errors = result.get("errors")
    if (result.get("session_id") != session_id
            or type(result.get("ok")) is not bool
            or not isinstance(gate, dict) or type(gate.get("blocked")) is not bool
            or not isinstance(errors, list) or any(not isinstance(e, str) for e in errors)):
        return None
    return {"ok": result["ok"], "gate_blocked": gate["blocked"], "errors": list(errors)}


def _daily_receipt_fields(project_root: Path, result: dict[str, Any]) -> dict[str, Any]:
    status = str(result.get("daily_memory_write_status") or "skipped")
    path = str(result.get("daily_memory_path") or "")
    identity = str(result.get("daily_memory_record_identity") or "")
    writer = str(result.get("daily_memory_writer") or MEMORY_WRITER_ID)
    error = str(result.get("daily_memory_write_error") or "")
    verified, reason = _verify_memory_write_claim(
        project_root, write_status=status, daily_memory_path=path,
        record_identity=identity, writer=writer, write_error=error,
    )
    return dict(
        memory_write_performed=status == "written",
        daily_memory_write_attempted=bool(result.get("daily_memory_write_attempted", False)),
        daily_memory_write_status=status,
        daily_memory_state_status=str(result.get("daily_memory_state_status") or "not_required"),
        daily_memory_path=path,
        daily_memory_record_identity=identity,
        daily_memory_writer=writer,
        daily_memory_write_error=error,
        memory_write_claim_verified=verified,
        memory_write_claim_verification_reason=reason,
    )


def _seal_direct_completion(lease, reserved, marker, gate, daily_outcome, *,
                            agent_id, trigger_mode, closeout_mode):
    root = ownership._lease(lease)
    sid = reserved["session_id"]
    receipt = {
        "schema_version": CLOSEOUT_RECEIPT_SCHEMA_VERSION,
        "timestamp": _utc_now_iso(),
        "session_id": sid,
        "agent_id": agent_id,
        "trigger_mode": trigger_mode,
        "entrypoint": ownership._RECOVERY_ENTRYPOINT,
        "exit_code": int(closeout_mode is not None and gate.blocked),
        "linked_head_commit": _resolve_head_commit(root),
        "closeout_artifact_path": str(root / ownership.TEXT),
        "checksum_of_cleaned_path": reserved["text_digest"],
        "r2_binding": ownership.receipt_binding(reserved),
        "hook_outcome": {
            "ok": False,
            "gate_blocked": gate.blocked,
            "errors": ["hook_outcome_unproven_after_interruption", *gate.errors],
        },
        "memory_eligibility_evaluated": False,
        "memory_write_required": False,
        "memory_eligibility_reason": "unknown_after_interruption",
        **_daily_receipt_fields(root, daily_outcome),
        "runtime_detection_status": "unknown",
        "sample_origin": _SAMPLE_ORIGIN_BY_TRIGGER.get(trigger_mode, "unknown"),
    }
    if closeout_mode is not None:
        receipt.update(closeout_mode=closeout_mode, sample_origin="unknown")
    return ownership.seal_interruption_checkpoint(lease, reserved, marker, receipt)


def _is_submodule_consumer(project_root: Path, framework_root: Path) -> bool:
    """True when project_root is an external consumer using a submodule framework."""
    root = project_root.resolve()
    fw = framework_root.resolve()
    if root == fw:
        return False
    if fw.is_relative_to(root):
        return True
    return (root / ".gitmodules").is_file() and (root / "governance" / "framework.lock.json").is_file()


def _verify_direct_closeout_framework_binding(
    lease, session_id: str | None,
) -> dict[str, Any] | None:
    """Re-verify Prepare-recorded framework binding under the R2 lease BEFORE side effects.

    Cooperative governance correctness boundary (Issue #360): prevents mid-session
    framework checkout/lock drift between Prepare and Stop from producing admissible
    closeout artifacts. Does not claim tamper-resistance against hostile local writers
    that modify validator Python files directly.

    Compatibility rules for candidates without ``framework_binding``:
    - Submodule consumers in ``OWNED`` state fail closed (``FRAMEWORK_BINDING_MISSING``).
    - Self-hosted framework closeouts, non-submodule unit-test fixtures, and pre-existing
      ``HOLD`` recovery records without ``framework_binding`` remain allowed.
    """
    if getattr(lease, "verified_handoff", None) is not None or not session_id:
        return
    project_root = ownership._lease(lease)
    owner = ownership._owner(lease)
    if owner is None or owner["session_id"] != session_id or owner["state"] == "RELEASED":
        return
    if owner["state"] == "HOLD" and owner.get("hold_reason") == "preparation_pending":
        return
    if owner["state"] == "OWNED":
        ownership._require_closeout_attested(lease, owner)
        ownership._require_gemini_handoff_request(lease, owner)
    ci = owner["candidate_identity"]
    cand_path = ownership._path(project_root, ci["relative_path"])
    if not cand_path.is_file() or ownership._digest(cand_path) != ci["sha256"]:
        return
    cand_payload = ownership._json(cand_path)
    if "framework_binding" in cand_payload:
        recorded = cand_payload["framework_binding"]
        if not isinstance(recorded, dict):
            raise PreparationError("FRAMEWORK_BINDING_INVALID: framework_binding must be an object")
        live = framework_binding_identity(project_root, _FRAMEWORK_ROOT)
        if live != recorded:
            raise PreparationError(
                "FRAMEWORK_BINDING_DRIFT: active framework binding differs from prepared candidate binding"
            )
    elif _is_submodule_consumer(project_root, _FRAMEWORK_ROOT) and owner["state"] != "HOLD":
        raise PreparationError(
            "FRAMEWORK_BINDING_MISSING: submodule consumer closeout requires framework_binding in candidate"
        )

    if "gate_policy_binding" in cand_payload:
        recorded_policy = cand_payload["gate_policy_binding"]
        if not isinstance(recorded_policy, dict):
            raise PreparationError("GATE_POLICY_BINDING_INVALID: gate_policy_binding must be an object")
        live_policy = gate_policy_binding_identity(project_root)
        if live_policy != recorded_policy:
            raise PreparationError(
                "GATE_POLICY_BINDING_DRIFT: active governance/gate_policy.yaml differs from prepared candidate binding"
            )
    elif _is_submodule_consumer(project_root, _FRAMEWORK_ROOT) and owner["state"] != "HOLD":
        raise PreparationError(
            "GATE_POLICY_BINDING_MISSING: submodule consumer closeout requires gate_policy_binding in candidate"
        )
    return cand_payload


def _codex_stop_skip_reason(lease, session_id: str) -> str | None:
    """Why this Codex Stop has no closeout to run, or None when it does.

    Codex fires Stop at the end of every turn. Only a session whose R2 owner record is
    this session in state OWNED (a prepared candidate) has a closeout to run; for any
    other turn there is nothing to close. Read-only, under the caller's lease. An owner
    record that cannot be validated raises, and a HOLD state for this session returns
    None, so begin_closeout reports those as the real failures they are.
    """
    owner = ownership._owner(lease)
    if owner is None:
        reason = "no R2 owner record; this session has not prepared a closeout"
        if ownership._path(ownership._lease(lease), ownership.TEXT).exists():
            reason += "; legacy shared closeout text is present"
        return reason
    if owner["session_id"] != session_id:
        return "the R2 owner record belongs to another session"
    if owner["state"] == "RELEASED":
        return "this session's closeout is already released"
    return None


def _verify_codex_stop_tool_claims(
    lease, session_id: str, candidate: dict[str, Any] | None,
) -> None:
    from runtime_hooks.core._canonical_closeout import (
        assess_session_closeout_binding,
        missing_verifiable_tool_evidence,
        read_session_envelope,
    )

    root = ownership._lease(lease)
    owner = ownership._matching(lease, session_id)
    if owner["state"] != "OWNED":
        return
    envelope = read_session_envelope(session_id, root) or {}
    ownership._require(
        envelope.get("schema_version") == "1.1" and envelope.get("provider") == "codex",
        "CODEX_IDENTITY_NOT_ROOT_BOUND",
    )
    ownership._payloads(lease, owner)
    binding = assess_session_closeout_binding(session_id, root, candidate)
    ownership._require(binding["status"] == "valid", "CODEX_CANDIDATE_BINDING_INVALID", binding["status"])

    # The stock wrapper supplies no execution event log to canonical closeout.
    # A test report can support CHECKS_RUN without proving a runtime tool claim.
    tools_used = candidate.get("tools_used")
    if not isinstance(tools_used, list):
        return
    missing = missing_verifiable_tool_evidence(tools_used, {})
    ownership._require(
        not missing,
        "CODEX_STOP_TOOL_EVIDENCE_MISSING",
        f"{', '.join(sorted(missing))}. Reprepare in the same session with an accurate "
        "tools_used inventory. Attribute external checks to their runner in CHECKS_RUN, "
        "keep the original referenced artifacts and name the work evidence in WORK_COMPLETED.",
    )


def _run_protected_closeout_with_lease(
    lease, *, session_id, transcript_path=None, agent_id="codex",
    trigger_mode="wrapper", entrypoint="governance_tools.session_closeout_entry",
    ledger_write_allowed=None, after_begin=None, after_run=None, before_receipt_material=None,
    generation: int | None = None, closeout_mode: str | None = None,
    begin_receipt_identity: str | None = None, resume_receipt_identity: str | None = None,
) -> dict:
    """Run under the caller's uninterrupted R2 lease; never acquire another lock.

    The after-begin callback durably binds a handoff attempt to the reservation.
    Failure leaves HOLD intact. Only the same verified handoff interrupted
    after reservation but before binding may resume its last unbound claim,
    and only when its recorded begin intent matches that reservation.
    Once bound, the core must never be replayed.
    """
    project_root = ownership._lease(lease)
    ownership._require(trigger_mode in ALLOWED_TRIGGER_MODES
                       and trigger_mode != "manual_fallback", "RELEASE_PROOF_INVALID")
    recovery_options = {}
    if closeout_mode is not None:
        ownership._require(
            closeout_mode == VSCODE_RECOVERY_MODE and agent_id == "copilot"
            and trigger_mode == "wrapper" and transcript_path is None and generation is not None,
            "RELEASE_PROOF_INVALID", "invalid VS Code recovery context",
        )
        _require_vscode_recovery_transcript_absent(project_root, session_id)
        recovery_options["closeout_mode"] = closeout_mode
    candidate = _verify_direct_closeout_framework_binding(lease, session_id)
    lease.codex_test_inputs = None
    # A direct wrapper has no tool event log either. Reject before reserving a
    # receipt so the same session can append a corrected candidate. A verified
    # handoff binds its own frozen inputs and does not supply a direct candidate.
    if agent_id.strip().lower() == "codex" and (
        trigger_mode == "native_hook"
        or (trigger_mode == "wrapper" and lease.verified_handoff is None)
    ):
        _verify_codex_stop_tool_claims(lease, session_id, candidate)
    if (lease.verified_handoff is None and candidate is not None
            and (ownership.read_session_envelope(session_id, project_root) or {}).get("provider") == "codex"):
        owner = ownership._matching(lease, session_id, generation)
        if owner["state"] == "OWNED" and ownership._codex_pytest_claim(project_root):
            ownership._require(trigger_mode in {"wrapper", "native_hook"}, "CODEX_TEST_TRIGGER_UNKNOWN",
                               "explicit wrapper or native_hook required for a test claim")
            ownership._require(agent_id.strip().lower() == "codex", "CODEX_IDENTITY_NOT_ROOT_BOUND")
            lease.codex_test_inputs = ownership._codex_test_inputs(lease, owner, candidate)
    if resume_receipt_identity is None:
        reserved = ownership.begin_closeout(lease, session_id, generation, receipt_identity=begin_receipt_identity)
    else:
        ownership._require(
            begin_receipt_identity is None and lease.verified_handoff is not None
            and lease.verified_handoff["session_id"] == session_id
            and after_begin is not None and trigger_mode == "wrapper" and closeout_mode is None,
            "RELEASE_PROOF_INVALID", "resume requires a verified handoff and attempt binding",
        )
        reserved = ownership.resume_begun_closeout(lease, session_id, generation, resume_receipt_identity)
    if after_begin is not None:
        after_begin(reserved)
    hook_options = {}
    if closeout_mode is not None:
        hook_options = dict(
            closeout_mode=closeout_mode, r2_lease=lease, r2_binding=ownership.receipt_binding(reserved),
        )
    if lease.verified_handoff is None:
        hook_options["before_completion"] = lambda marker, gate, daily: _seal_direct_completion(
            lease, reserved, marker, gate, daily,
            agent_id=agent_id, trigger_mode=trigger_mode, closeout_mode=closeout_mode,
        )
    result = run(
        project_root,
        transcript_path=transcript_path,
        hook_session_id=session_id,
        ledger_write_allowed=ledger_write_allowed,
        **hook_options,
    )
    hook_outcome = _capture_hook_outcome(result, session_id)
    if lease.codex_test_inputs is not None:
        ownership._require(
            result.get("closeout_status") == "valid"
            and (result.get("closeout_classification") or {}).get("evidence_consistency") == "consistent"
            and (result.get("per_layer_results") or {}).get("inconsistencies") == []
            and hook_outcome == {"ok": True, "gate_blocked": False, "errors": []},
            "RELEASE_PROOF_INVALID", "Codex closeout result is not consistent",
        )
    if closeout_mode is not None:
        canonical = ownership._json(ownership._path(
            project_root, f"artifacts/runtime/closeouts/{session_id}.json",
        ))
        ownership._require(
            hook_outcome is not None and result["closeout_status"] == "valid"
            and canonical.get("session_id") == session_id
            and canonical.get("closeout_status") == "valid"
            and ownership._completion(project_root, session_id, verify_canonical=True),
            "RELEASE_PROOF_INVALID", "valid canonical closeout required for recovery",
        )
    if after_run is not None:
        after_run(result)
    closeout_artifact_path = result.get("canonical_closeout_artifact") or result.get("closeout_file")
    if not isinstance(closeout_artifact_path, str):
        closeout_artifact_path = None
    eligibility_evaluated, memory_write_required, memory_eligibility_reason = _evaluate_memory_eligibility(result)

    # ── Stale-duplicate guard ─────────────────────────────────────────────
    # This post-pipeline guard only adjusts receipt eligibility when the
    # closeout content is unchanged; it cannot suppress earlier side effects.
    (
        memory_write_required,
        memory_eligibility_reason,
        stale_detected,
    ) = _apply_stale_duplicate_guard(
        project_root=project_root,
        closeout_artifact_path=closeout_artifact_path,
        memory_write_required=memory_write_required,
        memory_eligibility_reason=memory_eligibility_reason,
    )
    if stale_detected:
        print(
            "[session_closeout_entry] WARNING: artifacts/session-closeout.txt content "
            "is unchanged from the previous session (SHA256 match). "
            "Stale duplicate was detected after pipeline execution; this guard "
            "adjusts receipt eligibility only and does not prove that promotion "
            "or another earlier side effect was suppressed. "
            "Update artifacts/session-closeout.txt before ending the session "
            "(see AGENTS.md: MANDATORY CLOSEOUT OBLIGATION).",
            file=sys.stderr,
        )
    _sid = str(result.get("session_id", ""))

    # E2: extract memory authority guard surface from hook result.
    _ma = result.get("memory_authority") or {}
    # E3: extract memory workflow dispatch surface from hook result.
    _mw = result.get("memory_workflow") or {}

    gate_blocked = closeout_mode is not None and hook_outcome["gate_blocked"]
    exit_code = 1 if gate_blocked else 0
    trigger_context = dict(
        agent_id=agent_id,
        trigger_mode=trigger_mode,
        entrypoint=entrypoint,
        closeout_artifact_path=closeout_artifact_path,
        **recovery_options,
    )
    receipt_options = dict(
        **trigger_context,
        exit_code=exit_code,
        session_id=_sid,
        memory_eligibility_evaluated=eligibility_evaluated,
        memory_write_required=memory_write_required,
        memory_eligibility_reason=memory_eligibility_reason,
        **_daily_receipt_fields(project_root, result),
        memory_authority_guard_ran=bool(_ma.get("memory_authority_guard_ran", False)),
        memory_authority_scope=str(_ma.get("memory_authority_scope", "")),
        memory_authority_warning_codes=_ma.get("memory_authority_warning_codes") or [],
        memory_unbound_count=int(_ma.get("memory_unbound_count", 0)),
        memory_authority_baseline_id=str(_ma.get("memory_authority_baseline_id", "")),
        memory_authority_new_since_baseline=int(_ma.get("memory_authority_new_since_baseline", 0)),
        memory_authority_suppressed_by_baseline=int(_ma.get("memory_authority_suppressed_by_baseline", 0)),
        memory_authority_new_warning_codes=_ma.get("memory_authority_new_warning_codes") or [],
        memory_workflow_dispatch_ran=bool(_mw.get("memory_workflow_dispatch_ran", False)),
        memory_workflow_status=str(_mw.get("memory_workflow_status", "")),
        memory_task_classification=str(_mw.get("memory_task_classification", "")),
        memory_completion_claim_allowed=bool(_mw.get("memory_completion_claim_allowed", False)),
        memory_workflow_warning_codes=_mw.get("memory_workflow_warning_codes") or [],
        memory_workflow_blocker_codes=_mw.get("memory_workflow_blocker_codes") or [],
        memory_workflow_guard_summary=_mw.get("memory_workflow_guard_summary") or {},
        hook_outcome=hook_outcome,
        r2_lease=lease,
        before_receipt_material=before_receipt_material,
    )
    failure_stage = "receipt_write"
    try:
        receipt_path = _write_closeout_receipt(project_root, **receipt_options)
        if not gate_blocked:
            failure_stage = "release"
            ownership.finalize_release(lease, receipt_path)
    except Exception as exc:
        if closeout_mode is not None:
            try:
                _append_trigger_evidence(
                    project_root, session_id=session_id, exit_code=1,
                    failure_stage=failure_stage, error=str(exc), **trigger_context,
                )
            except OSError as audit_error:
                print(f"[session_closeout_entry] Could not write closeout trigger evidence: {audit_error}",
                      file=sys.stderr)
        raise
    evidence_path = _append_trigger_evidence(
        project_root, session_id=session_id, exit_code=exit_code, **trigger_context,
        **({"failure_stage": "gate", "error": "closeout gate blocked"} if gate_blocked else {}),
    )
    if closeout_mode is not None:
        result["exit_code"] = exit_code
    result["trigger_evidence_artifact"] = str(evidence_path)
    result["closeout_receipt_artifact"] = str(receipt_path)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Agent-agnostic session closeout entrypoint. "
            "Executes the governance closeout pipeline for the current project. "
            "Called by agent integrations (Claude stop hook, Copilot task, etc.) "
            "or manually at session end."
        )
    )
    parser.add_argument(
        "--project-root",
        required=True,
        help=(
            "Path to the project root. Required: the canonical artifact root is "
            "an explicit contract and is never derived from the current directory."
        ),
    )
    parser.add_argument(
        "--format",
        choices=["human", "json"],
        default="human",
        help="Output format (default: human)",
    )
    parser.add_argument(
        "--agent-id",
        default="unknown",
        help="Agent identifier for trigger evidence logging (default: unknown)",
    )
    parser.add_argument(
        "--session-id",
        help="Explicit session identity for manual closeout; must match stdin identity when both are present",
    )
    parser.add_argument(
        "--trigger-mode",
        default="unknown",
        choices=sorted(ALLOWED_TRIGGER_MODES),
        help="Trigger mode for evidence logging (default: unknown)",
    )
    parser.add_argument(
        "--no-ledger-write",
        action="store_true",
        help="Skip tracked runtime ledger appends and report skipped_no_write_mode statuses.",
    )
    # Read Stop hook stdin BEFORE argparse consumes anything.
    # Claude Code Stop hook pipes a JSON payload with transcript_path + session_id.
    # We extract transcript_path here so the ingest bridge can use it.
    _transcript_path: Path | None = None
    _hook_session_id: str | None = None
    try:
        if not sys.stdin.isatty():
            _raw_stdin = sys.stdin.read()
            if _raw_stdin.strip():
                _stop_payload = json.loads(_raw_stdin)
                if isinstance(_stop_payload, dict):
                    _transcript_path = _extract_transcript_path_from_stop_payload(_stop_payload)
                    _raw_sid = _stop_payload.get("session_id")
                    if isinstance(_raw_sid, str) and _raw_sid.strip():
                        _hook_session_id = _raw_sid.strip()
    except Exception:
        pass  # fail-silent — closeout must not fail if stdin is malformed

    args = parser.parse_args()

    # Codex native and manual closeout must not borrow another session's
    # repository-wide fallback marker. Reject before the pipeline or writers.
    explicit_session_id = args.session_id.strip() if args.session_id else None
    identity_error = None
    if explicit_session_id and _hook_session_id and explicit_session_id != _hook_session_id:
        identity_error = "CLI session_id conflicts with native payload session_id"
    if explicit_session_id:
        _hook_session_id = explicit_session_id
    # Copilot native_hook is the VS Code Stop execution point; other Copilot trigger modes
    # (synthetic smoke, verify) keep their existing behaviour.
    copilot_native = (args.agent_id.strip().lower() == "copilot" and args.trigger_mode == "native_hook")
    # Codex native_hook is the per-turn Codex Stop event (see _codex_stop_skip_reason).
    codex_native_stop = (args.agent_id.strip().lower() == "codex" and args.trigger_mode == "native_hook")
    if args.agent_id.strip().lower() == "codex" or copilot_native:
        import re
        if (not _hook_session_id
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", _hook_session_id)
                or re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", _hook_session_id, re.IGNORECASE)):
            identity_error = (f"{args.agent_id.strip().capitalize()} closeout requires a valid explicit "
                              "session_id; shared fallback is forbidden")
    if identity_error:
        if args.format == "json":
            print(json.dumps({"ok": False, "error": identity_error}))
        else:
            print(f"[session_closeout_entry] {identity_error}", file=sys.stderr)
        return 1

    try:
        project_root = _validate_explicit_project_root(args.project_root)
    except RootBindingError as exc:
        print(f"ROOT_BINDING_FAILURE: {exc}", file=sys.stderr)
        return 2

    # Copilot native closeout (owner ruling 2026-11-11): VS Code Stop and the Copilot CLI
    # sessionEnd of a prepared session. Before R2 is touched, the session must hold a
    # root-bound Copilot identity in this consumer, and the transcript must be the Copilot
    # runtime's own record of this session, written by the client that identity names, in
    # this consumer. Any doubt refuses with no state change.
    if copilot_native:
        from governance_tools import copilot_session_state as copilot_state
        from runtime_hooks.core._canonical_closeout import read_session_envelope
        try:
            envelope = read_session_envelope(_hook_session_id, project_root) or {}
            provider = envelope.get("provider")
            copilot_state._require(envelope.get("schema_version") == "1.1"
                                   and provider in copilot_state.PROVIDER_BY_CLIENT.values(),
                                   "COPILOT_IDENTITY_NOT_ROOT_BOUND")
            copilot_state._require(_transcript_path is not None, "COPILOT_TRANSCRIPT_MISSING")
            copilot_state.validate_transcript(_transcript_path, _hook_session_id, project_root,
                                              expected_provider=provider)
        except (ValueError, OSError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1

    # The existing writer cannot satisfy the v1.5 manual-fallback requirements.
    # Reject before consumption rather than strand a session without release proof.
    if args.trigger_mode == "manual_fallback":
        print(json.dumps({"ok": False, "error":
            "RELEASE_PROOF_INVALID: manual_fallback receipt production is not qualified for R2"}))
        return 1

    # R2 protects only this receipt-producing CLI, never run()/direct hooks.
    exclusion = ownership.execution_exclusion(project_root)
    try:
        lease = exclusion.__enter__()
    except (ValueError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    begun = False
    def mark_begun(_reserved):
        nonlocal begun
        begun = True

    try:
        if codex_native_stop:
            skip_reason = _codex_stop_skip_reason(lease, _hook_session_id)
            if skip_reason is not None:
                # Exit 0 with empty stdout is the Codex Stop success contract.
                print(f"[session_closeout_entry] Codex Stop: nothing to close this turn ({skip_reason})",
                      file=sys.stderr)
                return 0
        result = _run_protected_closeout_with_lease(
            lease, session_id=_hook_session_id, transcript_path=_transcript_path,
            agent_id=args.agent_id, trigger_mode=args.trigger_mode,
            ledger_write_allowed=resolve_ledger_write_allowed_from_no_write_flag(args.no_ledger_write),
            after_begin=mark_begun,
        )
    except Exception as exc:
        if not begun:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1
        _append_trigger_evidence(
            project_root,
            agent_id=args.agent_id,
            trigger_mode=args.trigger_mode,
            entrypoint="governance_tools.session_closeout_entry",
            exit_code=1,
            closeout_artifact_path=None,
            session_id=_hook_session_id,
            failure_stage="protected_closeout",
            error=str(exc),
        )
        if lease.codex_test_inputs is not None:
            # The reserved identity is the only receipt slot. An interruption
            # keeps HOLD and the trigger diagnostic, never a second receipt.
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            return 1
        _write_closeout_receipt(
            project_root,
            agent_id=args.agent_id,
            trigger_mode=args.trigger_mode,
            entrypoint="governance_tools.session_closeout_entry",
            exit_code=1,
            closeout_artifact_path=None,
            memory_eligibility_evaluated=False,
            memory_write_required=False,
            memory_write_performed=False,
            memory_eligibility_reason="closeout_pipeline_runtime_error",
            memory_write_claim_verified=False,
            memory_write_claim_verification_reason="pipeline_error",
            memory_authority_guard_ran=False,
            memory_authority_scope="",
            memory_authority_warning_codes=[],
            memory_unbound_count=0,
            memory_workflow_dispatch_ran=False,
            memory_workflow_status="",
            memory_task_classification="",
            memory_completion_claim_allowed=False,
            memory_workflow_warning_codes=[],
            memory_workflow_blocker_codes=[],
            memory_workflow_guard_summary={},
        )
        if args.format == "json":
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[session_closeout_entry] runtime error: {exc}", file=sys.stderr)
        return 1
    finally:
        # Execution exclusion ends; persistent HOLD survives any failure.
        exclusion.__exit__(None, None, None)

    if codex_native_stop:
        # Codex treats Stop stdout on exit 0 as its hook-response JSON and marks a run with
        # unrecognised fields as failed, so the closeout result goes to stderr instead. The
        # durable evidence is the receipt, completion and release record written above.
        print("[session_closeout_entry] Codex Stop closeout: "
              f"session_id={result.get('session_id')} closeout_status={result.get('closeout_status')} "
              f"receipt={result.get('closeout_receipt_artifact')}", file=sys.stderr)
    elif args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_human_result(result))

    # Exit 0 if pipeline ran. Content quality gaps are in the output, not exit code.
    return 0


if __name__ == "__main__":
    # This executable is also a native hook target without the Copilot bridge.
    # Validate before stripping: every downstream Git reader in this process
    # must see the same isolated environment, including provenance helpers.
    try:
        isolated_git_environment()
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        raise SystemExit(1)
    for name in tuple(os.environ):
        if name.upper().startswith("GIT_"):
            del os.environ[name]
    raise SystemExit(main())
