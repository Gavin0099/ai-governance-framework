#!/usr/bin/env python3
"""
Canonical closeout context loader for session_start.

Reads the most recent canonical closeout artifact and assembles a
continuity context block based on closeout_status injection rules.

Trust boundary:
  - Context requires a matching completion marker and root-bound session.
  - Never reads closeout_candidates/ or session-index.ndjson.
  - Graceful degradation: any failure returns a no-context result, never raises.

Injection rules by closeout_status (from docs/closeout-schema.md):
  valid                → inject task_intent + work_summary + open_risks
  content_insufficient → diagnostic warning only (no summary content)
  missing / schema_invalid / inconsistent → minimal status warning only
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

from runtime_hooks.core._canonical_closeout import (
    _UnverifiedCanonicalCloseout,
    _check_canonical_completion_content,
    _parse_aware_utc,
    _read_canonical_marker,
    _verified_canonical_digest,
    read_session_envelope,
)


class _CanonicalSnapshot(NamedTuple):
    path: Path
    data: dict[str, Any]
    raw: bytes
    marker: dict[str, Any] | None
    closed_at: datetime
    completed_at: datetime


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def load_closeout_context(project_root: Path) -> dict[str, Any]:
    """
    Load the most recent canonical closeout and return an injection context dict.

    GUARANTEE: never raises. Any failure (missing dir, bad JSON, empty dir)
    returns a degraded context with inject=False.

    Returns:
        {
            "inject": bool,
            "closeout_status": str | None,
            "session_id": str | None,
            "closed_at": str | None,
            "injection_level": "full" | "warning_only" | "none",
            "task_intent": str | None,          # only when injection_level = "full"
            "work_summary": str | None,         # only when injection_level = "full"
            "open_risks": list[str],            # only when injection_level = "full"
            "diagnostic": str | None,           # message for warning_only or none
        }
    """
    try:
        root = project_root.absolute()
        closeouts_dir = root / "artifacts/runtime/closeouts"
        if not closeouts_dir.is_dir():
            return _no_context()
        records = []
        for path in closeouts_dir.glob("*.json"):
            if path.resolve(strict=True) != path:
                return _no_context()
            raw = path.read_bytes()
            canonical = json.loads(raw.decode("utf-8"))
            if not isinstance(canonical, dict):
                return _no_context()
            records.append((path, canonical, raw))
        if not records:
            return _no_context()
        path, canonical, raw, marker, closed_at, completed_at = _select_latest_canonical(root, records)
        session_id = canonical.get("session_id")
        if session_id != path.stem:
            return _no_context()
        envelope = read_session_envelope(session_id, root)
        if envelope is None or envelope["schema_version"] != "1.1":
            return _no_context()
        _verified_canonical_digest(root, path, raw, envelope, marker, closed_at, completed_at)
        return _build_context(canonical)
    except Exception:
        # Context is optional; reader failures must not break session_start.
        return _no_context()


# ---------------------------------------------------------------------------
# Internal
# ---------------------------------------------------------------------------

def _select_latest_canonical(
    root: Path, records: list[tuple[Path, dict[str, Any], bytes]],
) -> _CanonicalSnapshot:
    """Require the newest marker and newest digest-backed closeout to agree."""
    marked = []
    unmarked = []
    for path, data, raw in records:
        closed_at = _parse_aware_utc(str(data.get("closed_at", "")))
        if closed_at is None:
            raise _UnverifiedCanonicalCloseout("invalid_timestamp")
        marker = _read_canonical_marker(root, path)
        if marker is None:
            unmarked.append(_CanonicalSnapshot(path, data, raw, None, closed_at, closed_at))
            continue
        completed_at = _parse_aware_utc(str(marker.get("completed_at", "")))
        if completed_at is None:
            raise _UnverifiedCanonicalCloseout("unverified_closeout")
        marked.append(_CanonicalSnapshot(path, data, raw, marker, closed_at, completed_at))

    marked.sort(key=lambda record: record.completed_at, reverse=True)
    if marked:
        latest = marked[0]
        assert latest.marker is not None
        if len(marked) > 1 and latest.completed_at == marked[1].completed_at:
            raise _UnverifiedCanonicalCloseout("inconsistent")
        if "canonical_closeout_sha256" not in latest.marker or "session_binding" not in latest.marker:
            raise _UnverifiedCanonicalCloseout("unverified_closeout")

        newest_verified_older = None
        for record in marked[1:]:
            assert record.marker is not None
            if "canonical_closeout_sha256" in record.marker:
                # A damaged digest-bearing record cannot disappear by backdating.
                _check_canonical_completion_content(record.raw, record.closed_at, record.marker, record.completed_at)
                if newest_verified_older is None or record.closed_at > newest_verified_older:
                    newest_verified_older = record.closed_at
            elif record.closed_at >= latest.closed_at:
                # The marker ordering already establishes strictly older completion.
                raise _UnverifiedCanonicalCloseout("unverified_closeout")

        if newest_verified_older is not None and newest_verified_older >= latest.closed_at:
            # Report a broken digest before comparing a timestamp it cannot vouch for.
            _check_canonical_completion_content(latest.raw, latest.closed_at, latest.marker, latest.completed_at)
            raise _UnverifiedCanonicalCloseout("inconsistent")

    # Unmarked records cannot authorize delivery, but an incomplete attempt
    # at or after the chosen closeout still blocks a fallback to it.
    unmarked.sort(key=lambda record: record.closed_at, reverse=True)
    if unmarked and (not marked or unmarked[0].closed_at >= marked[0].closed_at):
        if ((marked and unmarked[0].closed_at == marked[0].closed_at)
                or (len(unmarked) > 1 and unmarked[0].closed_at == unmarked[1].closed_at)):
            raise _UnverifiedCanonicalCloseout("inconsistent")
        return unmarked[0]
    # The caller verifies the selected digest and session binding before delivery.
    return marked[0]


def _build_context(canonical: dict[str, Any]) -> dict[str, Any]:
    """
    Apply injection rules from docs/closeout-schema.md — Downstream Consumer Rules.
    """
    status = canonical.get("closeout_status")
    session_id = canonical.get("session_id")
    closed_at = canonical.get("closed_at")

    if any(value is not None and not isinstance(value, str) for value in (status, session_id, closed_at)):
        return _no_context()

    if status == "valid":
        task_intent = canonical.get("task_intent")
        work_summary = canonical.get("work_summary")
        open_risks = canonical.get("open_risks", [])
        if (
            any(value is not None and not isinstance(value, str) for value in (task_intent, work_summary))
            or not isinstance(open_risks, list)
            or any(not isinstance(risk, str) for risk in open_risks)
        ):
            return _no_context()
        return {
            "inject": True,
            "closeout_status": status,
            "session_id": session_id,
            "closed_at": closed_at,
            "injection_level": "full",
            "task_intent": task_intent,
            "work_summary": work_summary,
            "open_risks": list(open_risks),
            "diagnostic": None,
        }

    if status == "content_insufficient":
        return {
            "inject": True,
            "closeout_status": status,
            "session_id": session_id,
            "closed_at": closed_at,
            "injection_level": "warning_only",
            "task_intent": None,
            "work_summary": None,
            "open_risks": [],
            "diagnostic": (
                "Previous session closeout quality insufficient: "
                "work_summary was empty or lacked evidence. "
                "Continuity context not available."
            ),
        }

    # missing / schema_invalid / inconsistent — minimal status note only
    _status_label = status or "unknown"
    return {
        "inject": True,
        "closeout_status": _status_label,
        "session_id": session_id,
        "closed_at": closed_at,
        "injection_level": "none",
        "task_intent": None,
        "work_summary": None,
        "open_risks": [],
        "diagnostic": f"Previous session closeout status: {_status_label}.",
    }


def _no_context() -> dict[str, Any]:
    """Return an empty context block when no canonical closeout is available."""
    return {
        "inject": False,
        "closeout_status": None,
        "session_id": None,
        "closed_at": None,
        "injection_level": "none",
        "task_intent": None,
        "work_summary": None,
        "open_risks": [],
        "diagnostic": None,
    }
