#!/usr/bin/env python3
"""
Canonical closeout producer.

Trust boundary:
  - AI output (candidate) is untrusted input.
  - This module validates, normalizes, and produces the canonical closeout artifact.
  - Only this module may write to artifacts/runtime/closeouts/.

Caller (run_session_end) is responsible for all IO before calling build_canonical_closeout():
  - load candidate via pick_latest_candidate()
  - supply closed_at from datetime.now()
  - supply existing_artifacts snapshot
  - supply runtime_signals from session

build_canonical_closeout() is a pure function: no filesystem IO, no timestamp generation.
Same inputs → same canonical output. Enables replay, audit re-run, dry-run testing.
"""

from __future__ import annotations

import hashlib
import contextlib
import json
import re
import stat
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from runtime_hooks.core._git_environment import isolated_git_environment

# Controlled vocabulary for closeout_status
_VALID_STATUSES = frozenset({
    "valid",
    "missing",
    "schema_invalid",
    "content_insufficient",
    "inconsistent",
})

# Tool names that imply verifiable execution traces.
# FROZEN TAXONOMY — do not extend without updating docs/closeout-schema.md.
# Matching is case-insensitive (lowercased before comparison).
# Normalization is NOT performed: "python -m pytest" does NOT match "pytest".
# Callers that want fuzzy matching must normalize tool names before supplying
# runtime_signals["tools_executed"].
_VERIFIABLE_TOOLS = frozenset({"pytest", "build", "lint", "test", "make"})

# Required fields in candidate payload
_CANDIDATE_REQUIRED_FIELDS: dict[str, type] = {
    "task_intent": str,
    "work_summary": str,
    "tools_used": list,
    "artifacts_referenced": list,
    "open_risks": list,
}

# Session ID lifecycle — written by /wrap-up, consumed by session_end
_CURRENT_SESSION_ID_FILE = ".current-session-id"
_RUNTIME_CURRENT_SESSION_ID_FILE = Path("artifacts/runtime/.current-session-id")
_CURRENT_SESSION_ID_STALENESS_SECONDS = 12 * 3600  # 12 hours
_SESSION_ENVELOPE_SCHEMA_VERSION = "1.0"
_ROOT_BOUND_ENVELOPE_SCHEMA_VERSION = "1.1"
# Each host keeps its own identity; a source label is never valid for another provider.
# github-copilot is the standalone Copilot CLI. VS Code agent mode runs on the same Copilot
# runtime and reads the same hook file, so the shared Copilot SessionStart decides between
# github-copilot and github-copilot-vscode from the client the runtime itself recorded for
# the session (governance_tools/copilot_session_state.py), never from which hook ran first.
_ROOT_BOUND_SOURCE_BY_PROVIDER = {
    "antigravity": "antigravity_session_start",
    "codex": "codex_session_start",
    "github-copilot-vscode": "vscode_session_start",
    "claude": "claude_session_start",
    "gemini": "gemini_session_start",
    "github-copilot": "copilot_cli_session_start",
}


def _consumer_worktree_root(path: Path) -> Path:
    """Resolve an existing Git worktree root, not merely a path spelling."""
    if not path.is_absolute():
        raise ValueError("Consumer root must be absolute")
    resolved = path.resolve(strict=True)
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(resolved), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=5,
        env=isolated_git_environment(),
    )
    if Path(result.stdout.strip()).resolve(strict=True) != resolved:
        raise ValueError("Consumer root must be the Git worktree root")
    return resolved


def _parse_aware_utc(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _resolve_head_commit(project_root: Path) -> str:
    try:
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
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _session_envelope_path(session_id: str, project_root: Path) -> Path:
    validate_session_id(session_id)
    return (
        project_root
        / "artifacts"
        / "runtime"
        / "sessions"
        / session_id
        / "session-envelope.json"
    )


def write_session_envelope(
    session_id: str,
    project_root: Path,
    *,
    provider: str = "unknown",
    started_at: str | None = None,
    repo_head_before: str | None = None,
    bound_consumer_root: Path | None = None,
) -> dict[str, Any]:
    """Create an envelope; only qualified Codex or VS Code SessionStart supplies a bound root.

    Unqualified/legacy callers retain v1.0. The provenance label is not an
    authentication mechanism. A bound envelope is never used to migrate history.
    """
    normalized_session_id = session_id.strip()
    if not normalized_session_id:
        raise ValueError("session_id is required")
    normalized_started_at = started_at or datetime.now(timezone.utc).isoformat()
    if _parse_aware_utc(normalized_started_at) is None:
        raise ValueError("started_at must be a timezone-aware ISO-8601 timestamp")

    path = _session_envelope_path(normalized_session_id, project_root)
    if bound_consumer_root is None and path.is_file():
        # Inspect the version directly: an invalid binding must not make an
        # existing v1.1 eligible for legacy downgrade either.
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            existing = None
        if isinstance(existing, dict) and existing.get("schema_version") == _ROOT_BOUND_ENVELOPE_SCHEMA_VERSION:
            raise ValueError("Legacy writer cannot overwrite a root-bound envelope")
    binding = None
    if bound_consumer_root is not None:
        root = _consumer_worktree_root(project_root)
        if provider not in _ROOT_BOUND_SOURCE_BY_PROVIDER or _consumer_worktree_root(bound_consumer_root) != root:
            raise ValueError("Bound envelope requires a root-bound provider (Codex or VS Code or Claude or Gemini) and matching consumer root")
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", normalized_session_id)
                or path.resolve() != root / "artifacts/runtime/sessions" / normalized_session_id / "session-envelope.json"):
            raise ValueError("Bound envelope path must remain in the session directory")
        marker = root / _RUNTIME_CURRENT_SESSION_ID_FILE
        if marker.resolve() != marker:
            raise ValueError("Session pointer must remain in the consumer root")
        if path.exists():
            raise ValueError("Existing envelope must not be overwritten or rebound")
        if (root / "artifacts/runtime/closeout-completions" / f"{normalized_session_id}.json").exists():
            raise ValueError("Completion marker exists; identity cannot be recreated")
        binding = {"consumer_root": str(root), "source": _ROOT_BOUND_SOURCE_BY_PROVIDER[provider]}
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": (_ROOT_BOUND_ENVELOPE_SCHEMA_VERSION if binding is not None
                           else _SESSION_ENVELOPE_SCHEMA_VERSION),
        "session_id": normalized_session_id,
        "started_at": normalized_started_at,
        "provider": provider.strip() or "unknown",
        "repo_head_before": (
            repo_head_before
            if repo_head_before is not None
            else _resolve_head_commit(project_root)
        ),
        "closeout_path": "artifacts/session-closeout.txt",
    }
    if binding is not None:
        payload["repo_binding"] = binding
        if provider == "github-copilot-vscode":
            try:
                from governance_tools.copilot_session_state import (
                    provider_for_session, session_state_dir,
                )

                if provider_for_session(normalized_session_id) == provider:
                    session_dir = session_state_dir(normalized_session_id).resolve()
                    payload["transcript_path"] = str(session_dir / "events.jsonl")
            except ModuleNotFoundError as exc:
                # Minimal framework bundles can still establish a session identity.
                if exc.name != "governance_tools.copilot_session_state":
                    raise
            except (ValueError, OSError, RuntimeError):
                # Identity can still start. Recovery requires this optional binding.
                pass
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    else:
        # Manual writers use plain text. Observe what is already present at
        # startup so a matching candidate cannot make unchanged text fresh.
        closeout_path = project_root / payload["closeout_path"]
        try:
            if closeout_path.resolve() == project_root.resolve() / payload["closeout_path"]:
                try:
                    closeout_mode = closeout_path.stat().st_mode
                except FileNotFoundError:
                    payload["legacy_closeout_at_start_sha256"] = None
                else:
                    if stat.S_ISREG(closeout_mode):
                        text = closeout_path.read_text(encoding="utf-8").strip()
                        payload["legacy_closeout_at_start_sha256"] = hashlib.sha256(
                            text.encode("utf-8")
                        ).hexdigest()
        except (OSError, ValueError, RuntimeError):
            # No observation is different from observing an absent closeout.
            pass
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _write_current_session_id_payload(
        normalized_session_id,
        project_root / _RUNTIME_CURRENT_SESSION_ID_FILE,
    )
    return {**payload, "artifact_path": str(path)}


def read_session_envelope(session_id: str, project_root: Path) -> dict[str, Any] | None:
    """Read and minimally validate the envelope for exactly one session."""
    if not is_valid_session_id(session_id):
        return None  # cannot name a session; reads keep their "not found" contract
    path = _session_envelope_path(session_id, project_root)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    version = payload.get("schema_version")
    if version not in (_SESSION_ENVELOPE_SCHEMA_VERSION, _ROOT_BOUND_ENVELOPE_SCHEMA_VERSION):
        return None
    if str(payload.get("session_id") or "") != session_id:
        return None
    if _parse_aware_utc(str(payload.get("started_at") or "")) is None:
        return None
    if version == _ROOT_BOUND_ENVELOPE_SCHEMA_VERSION:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", session_id):
            return None
        binding = payload.get("repo_binding")
        provider = payload.get("provider")
        expected_source = _ROOT_BOUND_SOURCE_BY_PROVIDER.get(provider) if isinstance(provider, str) else None
        if expected_source is None or not isinstance(binding, dict):
            return None
        raw_root = binding.get("consumer_root")
        if (binding.get("source") != expected_source
                or not isinstance(raw_root, str) or not raw_root.strip()):
            return None
        try:
            root = _consumer_worktree_root(project_root)
            if _consumer_worktree_root(Path(raw_root)) != root:
                return None
            # A relocated/symlinked envelope is not evidence for this target.
            expected = root / "artifacts/runtime/sessions" / session_id / "session-envelope.json"
            if (not expected.is_relative_to(root / "artifacts/runtime/sessions")
                    or path.resolve(strict=True) != expected
                    or expected.resolve(strict=True) != expected):
                return None
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            return None
    return {**payload, "artifact_path": str(path)}


# Session-binding status classes.
#
# A recoverable rejection means the operator can correct the input and re-run
# the SAME session id. It does NOT mean the rejection is soft: binding stays
# fail-closed, nothing is promoted, and no completion is claimed. The class is
# reported for reviewers; it is deliberately NOT the condition that guards the
# completion marker — session_end.run_session_end checks binding validity and
# canonical qualification separately before consuming an id.
#
# Scope note: these are the statuses produced by assess_session_closeout_binding
# (the structural axis). The hook-only content axis
# (`session_candidate_content_mismatch`) is NOT covered here; see the
# session-binding retryable state machine spec, Tranche 1b.
BINDING_CLASS_TERMINAL = "terminal"
BINDING_CLASS_RECOVERABLE = "recoverable"

_TERMINAL_BINDING_STATUSES = frozenset({
    "valid",             # structurally bound; qualification controls consumption
    "already_consumed",  # a previous run consumed it; nothing left to retry
})
_RECOVERABLE_BINDING_STATUSES = frozenset({
    "completion_marker_invalid",
    "session_envelope_missing",
    "session_candidate_missing",
    "session_candidate_mismatch",
    "candidate_generated_at_missing",
    "candidate_before_session_start",
})


def classify_binding_status(status: str) -> str:
    """Return the class of a structural session-binding status.

    An unrecognised status is reported as recoverable. That is the conservative
    direction: it never asserts that an unknown rejection is final, and it
    cannot widen consumption, because consumption is guarded separately.
    """
    if status in _TERMINAL_BINDING_STATUSES:
        return BINDING_CLASS_TERMINAL
    return BINDING_CLASS_RECOVERABLE


def assess_session_closeout_binding(
    session_id: str,
    project_root: Path,
    candidate_payload: dict[str, Any] | None,
    *,
    digest_replay_only: bool = False,
) -> dict[str, Any]:
    """Assess session ownership and consume-once state before side effects."""
    validate_session_id(session_id)
    canonical_path = project_root / "artifacts" / "runtime" / "closeouts" / f"{session_id}.json"
    completion_path = (
        project_root
        / "artifacts"
        / "runtime"
        / "closeout-completions"
        / f"{session_id}.json"
    )
    try:
        completion = _read_valid_closeout_completion(
            session_id,
            project_root,
            completion_path,
            require_digest=digest_replay_only,
        )
    except _InvalidCloseoutCompletionMarker:
        return {
            "status": "completion_marker_invalid",
            "session_id": session_id,
            "completion_marker_path": str(completion_path),
        }
    if completion is not None:
        binding = {
            "status": "already_consumed",
            "session_id": session_id,
            "canonical_closeout_path": str(canonical_path),
            "completion_marker_path": str(completion_path),
        }
        # Keep consumption structural. The runtime replay branch checks content
        # without treating a changed accepted artifact as permission to rerun.
        if "canonical_closeout_sha256" in completion:
            binding["canonical_closeout_sha256"] = completion["canonical_closeout_sha256"]
            artifacts = _completion_artifact_paths(project_root, completion.get("required_artifacts"))
            if not _completion_artifacts_available(artifacts):
                binding["completion_artifacts_missing_or_invalid"] = True
        return binding

    if digest_replay_only:
        return {"status": "not_enforced", "session_id": session_id}

    envelope = read_session_envelope(session_id, project_root)
    if envelope is None:
        return {"status": "session_envelope_missing", "session_id": session_id}
    if candidate_payload is None:
        return {
            "status": "session_candidate_missing",
            "session_id": session_id,
            "session_envelope_path": envelope["artifact_path"],
        }

    candidate_session_id = str(candidate_payload.get("session_id") or "")
    if candidate_session_id != session_id:
        return {
            "status": "session_candidate_mismatch",
            "session_id": session_id,
            "candidate_session_id": candidate_session_id,
            "session_envelope_path": envelope["artifact_path"],
        }

    started_at = _parse_aware_utc(str(envelope.get("started_at") or ""))
    generated_at = _parse_aware_utc(str(candidate_payload.get("generated_at") or ""))
    if generated_at is None:
        return {
            "status": "candidate_generated_at_missing",
            "session_id": session_id,
            "session_envelope_path": envelope["artifact_path"],
        }
    if started_at is None or generated_at < started_at:
        return {
            "status": "candidate_before_session_start",
            "session_id": session_id,
            "session_envelope_path": envelope["artifact_path"],
            "candidate_generated_at": generated_at.isoformat(),
            "session_started_at": started_at.isoformat() if started_at else "",
        }
    return {
        "status": "valid",
        "session_id": session_id,
        "session_envelope_path": envelope["artifact_path"],
        "candidate_generated_at": generated_at.isoformat(),
        "session_started_at": started_at.isoformat(),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def pick_latest_candidate(session_id: str, project_root: Path) -> dict[str, Any] | None:
    """
    Load the most recent candidate closeout for session_id.

    Returns the parsed dict, or None if no candidate exists.
    Candidates are stored at:
        artifacts/runtime/closeout_candidates/{session_id}/{timestamp}.json

    Timestamp filenames are lexicographically sortable (YYYYmmddTHHMMSSffffffZ).
    "Latest" means authoring precedence — last written, not most complete.
    """
    if not is_valid_session_id(session_id):
        return None  # cannot name a session; reads keep their "not found" contract
    candidates_dir = (
        project_root / "artifacts" / "runtime" / "closeout_candidates" / session_id
    )
    if not candidates_dir.is_dir():
        return None

    files = sorted(candidates_dir.glob("*.json"))
    if not files:
        return None

    latest = files[-1]
    try:
        return json.loads(latest.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_canonical_closeout(
    *,
    session_id: str,
    closed_at: str,
    candidate_payload: dict[str, Any] | None,
    existing_artifacts: frozenset[str],
    runtime_signals: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    Pure function: validate + normalize candidate → canonical closeout dict.

    GUARANTEE: never raises. Any input produces a valid canonical dict.
    The worst case is closeout_status = "missing" or "schema_invalid"; a
    canonical result is always assembled. Callers MUST NOT wrap this in
    try/except to suppress the return — the canonical dict is always usable.

    Does NOT perform filesystem IO, timestamp generation, or runtime dispatch.
    All external inputs must be supplied by the caller.

    closeout_status decision order:
        candidate_payload is None          → "missing"
        schema validation fails            → "schema_invalid"
        semantic validation: insufficient  → "content_insufficient"
        semantic validation: inconsistent  → "inconsistent"
        all checks pass                    → "valid"
    """
    if candidate_payload is None:
        return _make_canonical(session_id, closed_at, "missing", None)

    schema_ok, schema_reason = _validate_candidate_schema(candidate_payload)
    if not schema_ok:
        return _make_canonical(session_id, closed_at, "schema_invalid", candidate_payload)

    semantic_status = _run_semantic_validation(
        candidate=candidate_payload,
        existing_artifacts=existing_artifacts,
        runtime_signals=runtime_signals or {},
    )
    return _make_canonical(session_id, closed_at, semantic_status, candidate_payload)


def write_canonical_closeout(canonical: dict[str, Any], project_root: Path) -> Path:
    """
    Write canonical closeout artifact to artifacts/runtime/closeouts/{session_id}.json.
    Creates directory if needed. Returns the written path.
    """
    validate_session_id(canonical.get("session_id"))
    closeouts_dir = project_root / "artifacts" / "runtime" / "closeouts"
    closeouts_dir.mkdir(parents=True, exist_ok=True)
    path = closeouts_dir / f"{canonical['session_id']}.json"
    path.write_text(json.dumps(canonical, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _generate_session_id() -> str:
    """Generate a new session ID: session-{YYYYmmddTHHMMSS}-{hex6}."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    return f"session-{ts}-{uuid.uuid4().hex[:6]}"


# session_id is interpolated into artifact paths (closeouts/{id}.json,
# sessions/{id}/..., memory-candidates/{id}.json), so it is a path component and
# must never be able to carry a separator or a traversal segment.  The pattern is
# the union of what the platform adapters legitimately emit: Codex (alnum first,
# then [A-Za-z0-9_-]) and Copilot (may start with "_"/"-" and contain ".").
# It cannot start with "." so "." / ".." and hidden names never match.
SESSION_ID_PATTERN = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}\Z")
_WINDOWS_RESERVED_STEM = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?\Z", re.IGNORECASE)


class InvalidSessionIdError(ValueError):
    """Raised when a session_id is not safe to use as a path component."""


def is_valid_session_id(session_id: object) -> bool:
    return (
        isinstance(session_id, str)
        and SESSION_ID_PATTERN.match(session_id) is not None
        and not session_id.endswith(".")  # Windows silently strips trailing dots
        and _WINDOWS_RESERVED_STEM.match(session_id) is None
    )


def validate_session_id(session_id: object) -> str:
    """Return session_id unchanged if it is a safe path component, else raise.

    The value is deliberately not stripped or normalised: whatever is validated
    must be byte-identical to what is later used in the path.
    """
    if not is_valid_session_id(session_id):
        raise InvalidSessionIdError(
            f"unsafe session_id rejected before any write: {str(session_id)[:64]!r}"
        )
    return session_id  # type: ignore[return-value]


def write_current_session_id(session_id: str, project_root: Path) -> Path:
    """
    Persist session_id for the in-progress session.
    Written by /wrap-up before session end. Overwrites any prior file.
    Returns the path written.
    """
    path = project_root / _CURRENT_SESSION_ID_FILE
    return _write_current_session_id_payload(session_id, path)


def _write_current_session_id_payload(session_id: str, path: Path) -> Path:
    """Write one current-session marker to an explicit lifecycle path."""
    validate_session_id(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "session_id": session_id,
        "written_at": datetime.now(timezone.utc).isoformat(),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def read_current_session_id(
    project_root: Path,
    *,
    max_age_seconds: int = _CURRENT_SESSION_ID_STALENESS_SECONDS,
) -> str | None:
    """
    Read the stable session_id written by /wrap-up.

    Returns None if:
    - file does not exist (legacy path — wrap-up was not run)
    - file is malformed JSON or missing required fields
    - session_id is not a safe path component (see validate_session_id)
    - written_at is missing or unparseable (cannot assess staleness → reject)
    - file age exceeds max_age_seconds (stale from a prior session)

    Callers must call _generate_session_id() when this returns None.
    """
    paths = (
        project_root / _RUNTIME_CURRENT_SESSION_ID_FILE,
        project_root / _CURRENT_SESSION_ID_FILE,
    )
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            session_id = str(data.get("session_id") or "").strip()
            if not session_id:
                continue
            # An unsafe pointer is untrusted input, not a session identity:
            # ignore it so the caller falls back to a generated id.
            if not is_valid_session_id(session_id):
                continue
            written_at_str = str(data.get("written_at") or "").strip()
            if not written_at_str:
                continue
            written_at = datetime.fromisoformat(written_at_str)
            age_seconds = (datetime.now(timezone.utc) - written_at).total_seconds()
            if age_seconds > max_age_seconds:
                continue
            return session_id
        except Exception:
            continue
    return None


def candidate_timestamp() -> str:
    """
    Generate a lexicographically sortable timestamp string for candidate filenames.
    Format: YYYYmmddTHHMMSSffffffZ
    """
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def build_candidate_artifact(
    session_id: str,
    candidate: dict[str, Any],
    *,
    timestamp: str,
    generated_at: str,
) -> tuple[Path, dict[str, Any], bytes]:
    """Render a candidate without clock reads or filesystem mutation.

    The caller fixes identity/time first. Bytes are UTF-8 with LF; the legacy
    text writer retains its existing platform newline translation.
    This helper does not add validation or change candidate selection.
    """
    validate_session_id(session_id)
    relative = Path("artifacts/runtime/closeout_candidates") / session_id / f"{timestamp}.json"
    payload = dict(candidate)
    payload.setdefault("session_id", session_id)
    payload.setdefault("generated_at", generated_at)
    data = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return relative, payload, data


def write_candidate(
    session_id: str,
    project_root: Path,
    candidate: dict[str, Any],
    *,
    timestamp: str | None = None,
) -> Path:
    """
    Write a candidate closeout for session_id.
    Append-only: each call writes a new timestamped file.
    Called by /wrap-up, not by session_end.
    """
    ts = timestamp or candidate_timestamp()
    relative, _, data = build_candidate_artifact(
        session_id, candidate, timestamp=ts,
        generated_at=datetime.now(timezone.utc).isoformat(),
    )
    path = project_root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data.decode("utf-8"), encoding="utf-8")
    return path


class CloseoutContentMismatchError(ValueError):
    """The emitted canonical content cannot be accepted as qualified."""


def _completion_session_binding(envelope: dict[str, Any]) -> dict[str, Any]:
    return {key: envelope[key] for key in ("schema_version", "provider", "repo_binding")}


class _UnverifiedCanonicalCloseout(ValueError):
    pass


def _read_canonical_marker(root: Path, path: Path) -> dict[str, Any] | None:
    marker_path = root / "artifacts/runtime/closeout-completions" / path.name
    if marker_path.resolve() != marker_path or path.resolve(strict=True) != path:
        raise _UnverifiedCanonicalCloseout("workspace_mismatch")
    if not marker_path.exists():
        return None
    try:
        marker = _read_closeout_completion_payload(path.stem, marker_path)
    except _InvalidCloseoutCompletionMarker as exc:
        raise _UnverifiedCanonicalCloseout("unverified_closeout") from exc
    if marker is None:
        raise _UnverifiedCanonicalCloseout("unverified_closeout")
    if ("canonical_closeout_sha256" not in marker
            and _completion_artifact_paths(root, marker.get("required_artifacts")) is None):
        raise _UnverifiedCanonicalCloseout("unverified_closeout")
    return marker


def _check_canonical_completion_content(
    raw: bytes, closed_at: datetime, marker: dict[str, Any], completed_at: datetime,
) -> None:
    if (closed_at > completed_at
            or hashlib.sha256(raw).hexdigest() != marker.get("canonical_closeout_sha256")):
        raise _UnverifiedCanonicalCloseout("canonical_closeout_mismatch")


def _verified_canonical_digest(
    root: Path, path: Path, raw: bytes, envelope: dict[str, Any],
    marker: dict[str, Any] | None, closed_at: datetime, completed_at: datetime,
) -> str:
    """Verify the delivery snapshot without changing closeout replay semantics."""
    if marker is None:
        raise _UnverifiedCanonicalCloseout("missing_completion_receipt")
    digest = marker.get("canonical_closeout_sha256")
    artifacts = marker.get("required_artifacts")
    if (not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or _completion_artifact_paths(root, artifacts) is None
            or path.relative_to(root).as_posix() not in {item.replace("\\", "/") for item in artifacts}
            or marker.get("session_binding") != _completion_session_binding(envelope)):
        raise _UnverifiedCanonicalCloseout("unverified_closeout")
    _check_canonical_completion_content(raw, closed_at, marker, completed_at)
    return digest


def write_closeout_completion_marker(
    session_id: str,
    project_root: Path,
    required_artifacts: list[Path],
    *,
    canonical_closeout_sha256: str | None = None,
    session_binding_verified: bool = False,
    before_publish=None,
) -> Path:
    """Atomically mark a session consumed after all required artifacts exist."""
    validate_session_id(session_id)
    if canonical_closeout_sha256 is not None:
        # R2's lock does not cover every writer. Two entries can pass the replay guard
        # before the first marker is published, then both write. If the last write
        # replaces both files with a matching pair, replay returns ALREADY_CONSUMED
        # without detecting the double write. Only a final digest mismatch is refused;
        # restore trusted bytes matching the saved marker rather than rebuilding them.
        canonical_path = project_root / "artifacts/runtime/closeouts" / f"{session_id}.json"
        try:
            current_digest = hashlib.sha256(canonical_path.read_bytes()).hexdigest()
        except OSError as exc:
            raise CloseoutContentMismatchError(
                "canonical_closeout_changed_before_completion"
            ) from exc
        if current_digest != canonical_closeout_sha256:
            raise CloseoutContentMismatchError("canonical_closeout_changed_before_completion")
    missing = [str(path) for path in required_artifacts if not path.is_file()]
    if missing:
        raise FileNotFoundError(
            "closeout completion marker requires emitted artifacts: "
            + ", ".join(missing)
        )

    completion_dir = project_root / "artifacts" / "runtime" / "closeout-completions"
    completion_dir.mkdir(parents=True, exist_ok=True)
    path = completion_dir / f"{session_id}.json"
    payload = {
        "session_id": session_id,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "required_artifacts": [
            str(artifact.relative_to(project_root))
            for artifact in required_artifacts
        ],
    }
    if canonical_closeout_sha256 is not None:
        payload["canonical_closeout_sha256"] = canonical_closeout_sha256
        if session_binding_verified:
            envelope = read_session_envelope(session_id, project_root)
            if envelope is not None and envelope["schema_version"] == _ROOT_BOUND_ENVELOPE_SCHEMA_VERSION:
                payload["session_binding"] = _completion_session_binding(envelope)
    if before_publish is not None:
        try:
            payload["receipt_checkpoint_sha256"] = before_publish(payload)
        except Exception as exc:
            # Sealing is optional, so a broken stderr must not fail the closeout either.
            with contextlib.suppress(Exception):
                print(f"[closeout] could not seal receipt checkpoint ({type(exc).__name__})", file=sys.stderr)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


class _InvalidCloseoutCompletionMarker(ValueError):
    pass


def _read_valid_closeout_completion(
    session_id: str,
    project_root: Path,
    path: Path,
    *,
    require_digest: bool = False,
) -> dict[str, Any] | None:
    """Read consumption evidence, independently of artifact health for digest markers."""
    payload = _read_closeout_completion_payload(session_id, path)
    if payload is None or "canonical_closeout_sha256" in payload:
        return payload
    artifacts = _completion_artifact_paths(project_root, payload.get("required_artifacts"))
    if artifacts is None:
        raise _InvalidCloseoutCompletionMarker
    if not require_digest and _completion_artifacts_available(artifacts):
        return payload
    return None


def _read_closeout_completion_payload(session_id: str, path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as read_error:
        try:
            path.lstat()
        except FileNotFoundError:
            return None
        except OSError as stat_error:
            raise _InvalidCloseoutCompletionMarker from stat_error
        raise _InvalidCloseoutCompletionMarker from read_error
    except (OSError, ValueError, RecursionError) as exc:
        raise _InvalidCloseoutCompletionMarker from exc
    if not isinstance(payload, dict) or payload.get("session_id") != session_id:
        raise _InvalidCloseoutCompletionMarker
    return payload


def _completion_artifact_paths(project_root: Path, required_artifacts: Any) -> list[Path] | None:
    if not isinstance(required_artifacts, list) or not required_artifacts:
        return None
    root = project_root.resolve()
    artifacts = []
    for raw_path in required_artifacts:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        try:
            artifact = (root / raw_path).resolve()
            artifact.relative_to(root)
        except (OSError, RuntimeError, ValueError):
            return None
        artifacts.append(artifact)
    return artifacts


def _completion_artifacts_available(artifacts: list[Path] | None) -> bool:
    try:
        return artifacts is not None and all(artifact.is_file() for artifact in artifacts)
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Internal: schema validation
# ---------------------------------------------------------------------------

def _validate_candidate_schema(candidate: dict[str, Any]) -> tuple[bool, str]:
    """
    Check that candidate has all required fields with correct types.
    Returns (ok, reason).
    """
    if not isinstance(candidate, dict):
        return False, "candidate is not a dict"

    for field, expected_type in _CANDIDATE_REQUIRED_FIELDS.items():
        if field not in candidate:
            return False, f"missing required field: {field}"
        if not isinstance(candidate[field], expected_type):
            return False, f"field {field!r} has wrong type: expected {expected_type.__name__}"

    # All list elements must be strings
    for list_field in ("tools_used", "artifacts_referenced", "open_risks"):
        for item in candidate.get(list_field, []):
            if not isinstance(item, str):
                return False, f"field {list_field!r} contains non-string element"

    return True, "ok"


# ---------------------------------------------------------------------------
# Internal: semantic validation
# ---------------------------------------------------------------------------

def missing_verifiable_tool_evidence(
    tools_used: list[str], runtime_signals: dict[str, Any],
) -> set[str]:
    """Return canonical tool claims that lack a matching runtime signal."""
    claimed = {tool.lower() for tool in tools_used if isinstance(tool, str)} & _VERIFIABLE_TOOLS
    if not claimed:
        return set()
    observed = {
        tool.lower() for tool in (runtime_signals.get("tools_executed") or [])
        if isinstance(tool, str)
    }
    return claimed - observed


def _run_semantic_validation(
    *,
    candidate: dict[str, Any],
    existing_artifacts: frozenset[str],
    runtime_signals: dict[str, Any],
) -> str:
    """
    Minimal semantic validation. Returns the closeout_status string.

    Does NOT try to prove the candidate is truthful — only detects obvious gaps:
    - content_insufficient: work_summary empty, or no evidence at all
    - inconsistent: artifacts_referenced don't exist, or verifiable tools claimed
                    without corresponding runtime signal
    - valid: passes all checks
    """
    work_summary = (candidate.get("work_summary") or "").strip()
    tools_used = candidate.get("tools_used") or []
    artifacts_referenced = candidate.get("artifacts_referenced") or []

    # content_insufficient: work_summary empty
    if not work_summary:
        return "content_insufficient"

    # content_insufficient: no evidence whatsoever
    if not tools_used and not artifacts_referenced:
        return "content_insufficient"

    # inconsistent: artifacts_referenced files don't exist on disk
    for artifact in artifacts_referenced:
        if artifact and artifact not in existing_artifacts:
            return "inconsistent"

    # Every verifiable claim needs a matching runtime name (case-insensitive).
    # Command parsing and alias normalization remain the caller's responsibility.
    if missing_verifiable_tool_evidence(tools_used, runtime_signals):
        return "inconsistent"

    return "valid"


# ---------------------------------------------------------------------------
# Internal: canonical builder
# ---------------------------------------------------------------------------

def _make_canonical(
    session_id: str,
    closed_at: str,
    status: str,
    candidate: dict[str, Any] | None,
) -> dict[str, Any]:
    """
    Assemble the canonical closeout dict from validated inputs.
    When candidate is None or invalid, fields default to null/empty.
    """
    if candidate and status not in ("missing", "schema_invalid"):
        task_intent = candidate.get("task_intent") or None
        work_summary = candidate.get("work_summary") or None
        tools_used = list(candidate.get("tools_used") or [])
        artifacts_referenced = list(candidate.get("artifacts_referenced") or [])
        open_risks = list(candidate.get("open_risks") or [])
    else:
        task_intent = None
        work_summary = None
        tools_used = []
        artifacts_referenced = []
        open_risks = []

    return {
        "session_id": session_id,
        "closed_at": closed_at,
        "closeout_status": status,
        "task_intent": task_intent,
        "work_summary": work_summary,
        "evidence_summary": {
            "tools_used": tools_used,
            "artifacts_referenced": artifacts_referenced,
        },
        "open_risks": open_risks,
    }
