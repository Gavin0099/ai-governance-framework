"""R2 cooperative shared-text ownership. Does not author candidates or summaries.

Only the receipt-producing main() CLI participates in protected closeout.
Direct hook/core callers and arbitrary filesystem writers are not protected.
"""
from __future__ import annotations

import argparse
import errno
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import threading
from typing import Any
import uuid

from runtime_hooks.core._canonical_closeout import (
    _consumer_worktree_root, assess_session_closeout_binding,
    pick_latest_candidate, read_session_envelope,
)

AREA = "artifacts/runtime/shared-closeout"
TEXT = "artifacts/session-closeout.txt"
VSCODE_RECOVERY_MODE = "protected_recovery_after_session_end_timeout"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_RECEIPT_TIMESTAMP = "%Y%m%dT%H%M%S%fZ"
_RECEIPT_ID = re.compile(r"[0-9]{8}T[0-9]{12}Z_r2_[0-9a-f]{32}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_CANONICAL_CLOSEOUT_MISMATCH = "canonical_closeout_digest_mismatch"
_RECOVERY_ENTRYPOINT = "governance_tools.shared_closeout_ownership.recover-interruption"
_is_reserved_path = getattr(os.path, "isreserved", lambda part: Path(part).is_reserved())
_LIVE: dict[int, "Lease"] = {}
_FIELDS = {"schema_version", "consumer_root", "session_id", "generation",
           "candidate_identity", "text_digest", "state", "hold_reason",
           "receipt_identity", "receipt_sha256"}


class OwnershipError(ValueError):
    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


class _CanonicalCloseoutMismatch(OwnershipError):
    def __init__(self):
        super().__init__("RELEASE_PROOF_INVALID", _CANONICAL_CLOSEOUT_MISMATCH)


def _require(condition: bool, code: str, detail: str = "") -> None:
    if not condition:
        raise OwnershipError(code, detail)


def _path(root: Path, relative: str) -> Path:
    rel = Path(relative)
    _require(not rel.is_absolute() and ".." not in rel.parts, "INVALID_OWNER", "unsafe path")
    path = root / rel
    _require(path.is_relative_to(root) and path.resolve() == path,
             "INVALID_OWNER", "redirected artifact path")
    return path


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OwnershipError("INVALID_OWNER", str(path)) from exc
    _require(isinstance(value, dict), "INVALID_OWNER", "object required")
    return value


def _bytes(value: dict) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise OwnershipError("PAYLOAD_MISMATCH", str(path)) from exc


@dataclass(frozen=True)
class _CodexTestInputs:
    session_id: str
    generation: int
    head: str
    report_sha256: str
    latest_sha256: str


@dataclass(eq=False)
class Lease:
    root: Path
    pid: int
    thread: int
    verified_handoff: dict | None = None
    codex_test_inputs: _CodexTestInputs | None = None


def _lease(lease: Lease) -> Path:
    _require(_LIVE.get(id(lease)) is lease and lease.pid == os.getpid()
             and lease.thread == threading.get_ident(), "R2_BUSY", "live process lease required")
    return lease.root


@contextmanager
def execution_exclusion(consumer_root: Path, *, create: bool = True):
    """Nonblocking OS exclusion; no process-local fallback or lock-file deletion."""
    root = _consumer_worktree_root(Path(consumer_root))
    path = _path(root, AREA + "/execution.lock")
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), 0o600)
    locked = False
    lease = Lease(root, os.getpid(), threading.get_ident())
    try:
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            elif os.name == "posix":
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                raise OSError("unsupported OS lock backend")
            locked = True
        except (OSError, ImportError) as exc:
            # Diagnostic callers must distinguish contention from an unavailable
            # backend. Default execution preserves its existing fail-closed code.
            busy = isinstance(exc, OSError) and exc.errno in {errno.EACCES, errno.EAGAIN}
            code = "R2_BUSY" if create or busy else "R2_LOCK_UNKNOWN"
            raise OwnershipError(code, "OS exclusion unavailable") from exc
        _LIVE[id(lease)] = lease
        yield lease
    finally:
        _LIVE.pop(id(lease), None)
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _publish(lease: Lease, relative: str, value: dict, *, replace: bool = False) -> Path:
    root = _lease(lease)
    path = _path(root, relative)
    data = _bytes(value)
    if path.exists() and not replace:
        _require(path.read_bytes() == data, "RELEASE_PROOF_INVALID", "conflicting published record")
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _path(root, relative)
        temporary.replace(path)
        _require(path.read_bytes() == data, "RELEASE_PROOF_INVALID", "publication read-back failed")
    finally:
        temporary.unlink(missing_ok=True)
    return path


def _identity(root: Path, sid: str) -> None:
    _require(isinstance(sid, str) and bool(_ID.fullmatch(sid)), "INVALID_OWNER", "unsafe session")
    _path(root, f"artifacts/runtime/sessions/{sid}/session-envelope.json")
    envelope = read_session_envelope(sid, root)
    _require(envelope is not None and envelope.get("schema_version") == "1.1",
             "INVALID_OWNER", "qualified R1 binding required")


def _completion(root: Path, sid: str, *, verify_canonical: bool = False) -> bool:
    path = _path(root, f"artifacts/runtime/closeout-completions/{sid}.json")
    if not path.exists():
        return False
    data = _json(path)
    required = data.get("required_artifacts")
    _require(data.get("session_id") == sid and isinstance(required, list) and bool(required),
             "INVALID_OWNER", "invalid consumption evidence")
    if verify_canonical and "canonical_closeout_sha256" in data:
        canonical = _path(root, f"artifacts/runtime/closeouts/{sid}.json")
        try:
            canonical_digest = _digest(canonical)
        except OwnershipError as exc:
            raise _CanonicalCloseoutMismatch() from exc
        if canonical_digest != data["canonical_closeout_sha256"]:
            raise _CanonicalCloseoutMismatch()
    for name in required:
        _require(isinstance(name, str) and bool(name), "INVALID_OWNER")
        _require(_path(root, name).is_file(), "INVALID_OWNER", "missing consumption artifact")
    return True


def _candidate(root: Path, sid: str, value: Any) -> None:
    _require(isinstance(value, dict) and set(value) == {"relative_path", "sha256"}, "INVALID_OWNER")
    rel, sha = value["relative_path"], value["sha256"]
    _require(isinstance(rel, str) and isinstance(sha, str) and bool(_SHA.fullmatch(sha)), "INVALID_OWNER")
    path = _path(root, rel)
    directory = _path(root, f"artifacts/runtime/closeout_candidates/{sid}")
    _require(path.parent == directory and path.suffix == ".json", "INVALID_OWNER", "candidate path")


def _owner(lease: Lease) -> dict | None:
    root = _lease(lease)
    path = _path(root, AREA + "/owner.json")
    if not path.exists():
        return None
    o = _json(path)
    _require(set(o) == _FIELDS and o["schema_version"] == "1.0"
             and o["consumer_root"] == str(root), "INVALID_OWNER")
    _identity(root, o["session_id"])
    _require(type(o["generation"]) is int and o["generation"] > 0, "INVALID_OWNER")
    _candidate(root, o["session_id"], o["candidate_identity"])
    _require(isinstance(o["text_digest"], str) and bool(_SHA.fullmatch(o["text_digest"])), "INVALID_OWNER")
    _require(isinstance(o["state"], str) and (o["hold_reason"] is None or isinstance(o["hold_reason"], str))
             and o["state"] in {"OWNED", "HOLD", "RELEASED"}
             and o["hold_reason"] in {None, "preparation_pending", "closeout_pending", "failed",
                                      _CANONICAL_CLOSEOUT_MISMATCH}, "INVALID_OWNER")
    rid, sha = o["receipt_identity"], o["receipt_sha256"]
    _require(rid is None or (isinstance(rid, str) and bool(_RECEIPT_ID.fullmatch(rid))), "INVALID_OWNER")
    _require(sha is None or (isinstance(sha, str) and bool(_SHA.fullmatch(sha))), "INVALID_OWNER")
    _require((o["state"] == "HOLD") == (o["hold_reason"] is not None), "INVALID_OWNER")
    if o["state"] == "RELEASED":
        _require(rid is not None and sha is not None, "INVALID_OWNER")
    if o["state"] == "OWNED" or o["hold_reason"] == "preparation_pending":
        _require(rid is None and sha is None, "INVALID_OWNER")
    if o["hold_reason"] in {"closeout_pending", _CANONICAL_CLOSEOUT_MISMATCH}:
        _require(rid is not None, "INVALID_OWNER")
    return o


def _matching(lease: Lease, sid: str, generation: int | None = None) -> dict:
    o = _owner(lease)
    if o is None:
        code = "AMBIGUOUS_LEGACY_STATE" if _path(lease.root, TEXT).exists() else "INVALID_OWNER"
        raise OwnershipError(code, "owner required")
    _require(o["session_id"] == sid, "OWNER_CONFLICT")
    if generation is not None:
        _require(type(generation) is int and o["generation"] == generation, "GENERATION_MISMATCH")
    return o


def _receipt_sessions(root: Path, receipts: Path) -> set[str]:
    """Session ids named by readable receipts; the receipt check below stays authoritative."""
    named: set[str] = set()
    if receipts.exists():
        for p in receipts.iterdir():
            # Same path guard as the receipt check, before anything is read.
            _path(root, p.relative_to(root).as_posix())
            if not p.is_file():
                continue
            try:
                other = json.loads(p.read_text(encoding="utf-8")).get("session_id")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(other, str):
                named.add(other)
    return named


def _finished_without_candidate(root: Path, sid: str, receipt_sessions: set[str]) -> bool:
    """A session end that recorded no candidate has nothing to reconcile (#256, 2026-11-07).

    Its closeout record says ``missing``; the session has an identity, no closeout
    candidate and no receipt. Shared text and release records were refused above.
    """
    record = _path(root, f"artifacts/runtime/closeouts/{sid}.json")
    if not record.is_file() or read_session_envelope(sid, root) is None:
        return False
    try:
        data = _json(record)
    except OwnershipError:
        return False
    return (data.get("session_id") == sid and data.get("closeout_status") == "missing"
            and not _path(root, f"artifacts/runtime/closeout_candidates/{sid}").exists()
            and sid not in receipt_sessions)


def _initial(root: Path, sid: str) -> None:
    _require(not _path(root, TEXT).exists(), "AMBIGUOUS_LEGACY_STATE")
    area = _path(root, AREA)
    _require(all(p.name == "execution.lock" for p in area.iterdir()), "AMBIGUOUS_LEGACY_STATE")
    receipts = _path(root, "artifacts/runtime/closeout-receipts")
    receipt_sessions = _receipt_sessions(root, receipts)
    # ADR-0002 D1/D2: sessions/ is the identity registry. An envelope alone is
    # identity, not a closeout obligation (IDENTITY_ONLY). The acquiring
    # session's directory keeps its containment check, now with its own code
    # (D3). Another session whose directory holds more than its envelope is not
    # identity-only and still needs completion, as before; whether such files
    # may ever be legitimate is ADR-0002's deferred question 2.
    sessions = _path(root, "artifacts/runtime/sessions")
    if sessions.exists():
        for item in sessions.iterdir():
            _path(root, item.relative_to(root).as_posix())
            _require(bool(_ID.fullmatch(item.name)), "AMBIGUOUS_LEGACY_STATE")
            stray = (sorted(p for p in item.iterdir() if p.name != "session-envelope.json")
                     if item.is_dir() else [item])
            if not stray:
                continue
            if item.name == sid:
                raise OwnershipError("SESSION_DIR_UNEXPECTED_FILE", stray[0].relative_to(root).as_posix())
            _require(read_session_envelope(item.name, root) is not None and _completion(root, item.name),
                     "AMBIGUOUS_LEGACY_STATE", "active or orphan lifecycle evidence")
    # Closeout-side state that is unknown, orphan or active cannot initialize FREE.
    # closeout-requests/ is handoff state: it needs completion, never the ruling.
    for directory, envelope_dir in (("closeout_candidates", True), ("closeout-requests", True),
                                     ("closeout-completions", False), ("closeouts", False),
                                     ("candidates", False), ("curated", False),
                                     ("summaries", False), ("verdicts", False), ("traces", False)):
        parent = _path(root, "artifacts/runtime/" + directory)
        if not parent.exists():
            continue
        for item in parent.iterdir():
            _path(root, item.relative_to(root).as_posix())
            other = item.name if envelope_dir else item.stem
            _require(bool(_ID.fullmatch(other)), "AMBIGUOUS_LEGACY_STATE")
            # The ruling covers only the JSON records a session end writes.
            ruled = (not envelope_dir and item.is_file() and item.suffix == ".json"
                     and _finished_without_candidate(root, other, receipt_sessions))
            _require((read_session_envelope(other, root) is not None and _completion(root, other))
                     or ruled,
                     "AMBIGUOUS_LEGACY_STATE", "active or orphan lifecycle evidence")
    if receipts.exists():
        for p in receipts.iterdir():
            data = _json(_path(root, p.relative_to(root).as_posix()))
            other = data.get("session_id")
            _require(isinstance(other, str) and bool(_ID.fullmatch(other)) and _completion(root, other),
                     "AMBIGUOUS_LEGACY_STATE", "unexplained receipt")


def _payloads(lease: Lease, o: dict) -> None:
    root = _lease(lease)
    ci = o["candidate_identity"]
    candidate = _path(root, ci["relative_path"])
    files = sorted(candidate.parent.glob("*.json"))
    _require(bool(files) and files[-1] == candidate, "PAYLOAD_MISMATCH", "selected candidate changed")
    _require(_digest(candidate) == ci["sha256"] and _digest(_path(root, TEXT)) == o["text_digest"],
             "PAYLOAD_MISMATCH")


def _closeout_request_slot(root: Path, session_id: str) -> Path:
    """Existence alone freezes preparation; R2 deliberately does not parse requests."""
    _require(isinstance(session_id, str) and bool(_ID.fullmatch(session_id)),
             "INVALID_OWNER", "unsafe session")
    return _path(root, f"artifacts/runtime/closeout-requests/{session_id}/request.json")


def _require_unrequested(lease: Lease, session_id: str) -> None:
    slot = _closeout_request_slot(_lease(lease), session_id)
    _require(not slot.exists(), "CLOSEOUT_REQUESTED", "preparation is frozen")


def acquire_owner(lease: Lease, session_id: str, candidate_identity: dict, text_digest: str) -> dict:
    root = _lease(lease)
    _require_unrequested(lease, session_id)
    _identity(root, session_id)
    _require(not _completion(root, session_id), "CONSUMED_SESSION")
    _candidate(root, session_id, candidate_identity)
    _require(isinstance(text_digest, str) and bool(_SHA.fullmatch(text_digest)), "INVALID_OWNER")
    candidate = _path(root, candidate_identity["relative_path"])
    _require(not candidate.exists(), "PAYLOAD_MISMATCH", "retry must append a new candidate")
    o = _owner(lease)
    if o is None:
        _initial(root, session_id)
        generation = 1
    else:
        if o["state"] == "RELEASED":
            if _closeout_request_slot(root, o["session_id"]).exists():
                # Bounded handoff integration: validate the full immutable proof,
                # never treat finalized.json existence as permission to advance.
                # Lazy import keeps ordinary preparation independent of handoff.
                from governance_tools.closeout_handoff import validate_finalization
                validate_finalization(lease, o["session_id"], expected_owner=o)
            _verify_release(lease, o)
        else:
            _require(o["session_id"] == session_id, "OWNER_CONFLICT")
            if (o["state"] == "HOLD" and o["receipt_identity"] is not None
                    and (read_session_envelope(session_id, root) or {}).get("provider") == "codex"):
                _payloads(lease, o)
                _require(not _codex_pytest_claim(root), "RELEASE_PROOF_INVALID",
                         "cannot replace a reserved Codex test closeout")
        generation = o["generation"] + 1
    new = dict(schema_version="1.0", consumer_root=str(root), session_id=session_id,
               generation=generation, candidate_identity=dict(candidate_identity), text_digest=text_digest,
               state="HOLD", hold_reason="preparation_pending", receipt_identity=None, receipt_sha256=None)
    _publish(lease, AREA + "/owner.json", new, replace=True)
    return new


def confirm_prepared(lease: Lease, session_id: str, generation: int) -> dict:
    _require_unrequested(lease, session_id)
    o = _matching(lease, session_id, generation)
    _require(o["state"] == "HOLD" and o["hold_reason"] == "preparation_pending", "INVALID_OWNER")
    _require(not _completion(lease.root, session_id), "CONSUMED_SESSION")
    _payloads(lease, o)
    binding = assess_session_closeout_binding(session_id, lease.root, pick_latest_candidate(session_id, lease.root))
    _require(binding["status"] == "valid", "PAYLOAD_MISMATCH", "candidate session binding")
    o.update(state="OWNED", hold_reason=None)
    _publish(lease, AREA + "/owner.json", o, replace=True)
    return o


# Providers whose release requires an owner closeout attestation (#233). The
# provider is read from the canonical session envelope, never from a
# caller-supplied agent_id, which any entry point can fill in freely.
_ATTESTATION_REQUIRED_PROVIDERS = frozenset({"claude", "gemini"})


def _require_closeout_attested(lease, owner: dict) -> None:
    """Authorization is checked where every release path converges.

    Both normal release and interruption recovery call this same check.
    Cooperative threat model: this records that the owner asked, it does not
    authenticate who ran the command.
    """
    envelope = read_session_envelope(owner["session_id"], _lease(lease)) or {}
    if envelope.get("provider") not in _ATTESTATION_REQUIRED_PROVIDERS:
        return
    # Lazy import: the attestation module builds on this one.
    from governance_tools import closeout_attestation
    closeout_attestation.require(lease, owner)


def bind_verified_handoff(lease: Lease, *, session_id: str, provider: str,
                          request_id: str, attempt_relpath: str) -> None:
    """Record a same-lock verified handoff claim on the live lease before begin_closeout."""
    root = _lease(lease)
    _require(isinstance(attempt_relpath, str) and bool(attempt_relpath)
             and _path(root, attempt_relpath).is_file(), "RELEASE_PROOF_INVALID",
             "verified handoff attempt file is required")
    lease.verified_handoff = {"session_id": session_id, "provider": provider,
                              "request_id": request_id, "attempt_relpath": attempt_relpath}


def _require_gemini_handoff_request(lease, owner: dict) -> None:
    """Gemini sessions may only enter HOLD from an active verified handoff attempt on the same lease."""
    root = _lease(lease)
    envelope = read_session_envelope(owner["session_id"], root) or {}
    if envelope.get("provider") != "gemini":
        return
    vh = getattr(lease, "verified_handoff", None)
    _require(
        isinstance(vh, dict)
        and vh.get("provider") == "gemini"
        and vh.get("session_id") == owner["session_id"]
        and isinstance(vh.get("request_id"), str) and bool(vh["request_id"])
        and isinstance(vh.get("attempt_relpath"), str) and bool(vh["attempt_relpath"])
        and _path(root, vh["attempt_relpath"]).is_file(),
        "RELEASE_PROOF_INVALID",
        "gemini closeout requires an active verified handoff attempt under this lock",
    )


def mint_receipt_identity() -> str:
    return datetime.now(timezone.utc).strftime(_RECEIPT_TIMESTAMP) + "_r2_" + uuid.uuid4().hex


def begin_closeout(lease: Lease, session_id: str, generation: int | None = None, *,
                   receipt_identity: str | None = None) -> dict:
    o = _matching(lease, session_id, generation)
    _require(not _completion(lease.root, session_id), "CONSUMED_SESSION")
    _require(o["state"] == "OWNED", "INVALID_OWNER", "prepared owner required")
    # Authorization is checked here as well as at finalize_release, and it is
    # the same check, not a second mechanism. finalize_release is the only point
    # every release path converges on, so it stays the backstop; refusing here
    # means an unattested attempt never runs the closeout, so it cannot burn a
    # receipt reservation or leave a completion marker that would block the
    # next session while this one is still unreleased.
    _require_closeout_attested(lease, o)
    _require_gemini_handoff_request(lease, o)
    _payloads(lease, o)
    if receipt_identity is None:
        receipt_identity = mint_receipt_identity()
    else:
        _require(isinstance(receipt_identity, str) and _RECEIPT_ID.fullmatch(receipt_identity),
                 "INVALID_OWNER", "invalid receipt identity")
        try:
            datetime.strptime(receipt_identity.partition("_r2_")[0], _RECEIPT_TIMESTAMP)
        except ValueError as exc:
            raise OwnershipError("INVALID_OWNER", "invalid receipt timestamp") from exc
    o.update(state="HOLD", hold_reason="closeout_pending", receipt_identity=receipt_identity)
    _publish(lease, AREA + "/owner.json", o, replace=True)
    return o


def resume_begun_closeout(lease: Lease, session_id: str, generation: int, receipt_identity: str) -> dict:
    """Recheck an existing reservation without publishing. The handoff proves the claim is unbound."""
    _require(generation is not None, "GENERATION_MISMATCH")
    o = _matching(lease, session_id, generation)
    _require(not _completion(lease.root, session_id), "CONSUMED_SESSION")
    _require(o["state"] == "HOLD" and o["hold_reason"] == "closeout_pending"
             and o["receipt_identity"] == receipt_identity, "INVALID_OWNER", "pending reservation required")
    _require_closeout_attested(lease, o)
    _require_gemini_handoff_request(lease, o)
    _payloads(lease, o)
    return o


def receipt_binding(o: dict) -> dict:
    return dict(schema_version="1.0", consumer_root=o["consumer_root"], session_id=o["session_id"],
                generation=o["generation"], candidate_identity=dict(o["candidate_identity"]),
                expected_text_digest=o["text_digest"], receipt_identity=o["receipt_identity"])


def _receipt_relative(o: dict) -> str:
    return f'artifacts/runtime/closeout-receipts/closeout_receipt_{o["receipt_identity"]}.json'


def _receipt_schema(data: dict) -> None:
    """Validate this receipt schema's bounded vocabulary without core extras.

    Unknown schema keywords fail closed. JSON Schema format remains annotation,
    matching the previous validator without an opt-in format checker.
    """
    schema = _json(Path(__file__).resolve().parents[1] / "schemas/closeout_receipt.schema.json")
    allowed = {"$schema", "$id", "title", "description", "format", "type",
               "required", "properties", "additionalProperties", "items", "enum",
               "const", "minLength", "minimum", "pattern", "allOf", "if", "then"}

    def supported(node):
        _require(isinstance(node, dict) and not (set(node) - allowed),
                 "RELEASE_PROOF_INVALID", "unsupported receipt schema keyword")
        _require(node.get("type") in {None, "object", "array", "string", "integer", "boolean"},
                 "RELEASE_PROOF_INVALID", "unsupported receipt schema type")
        _require(type(node.get("additionalProperties", True)) is bool,
                 "RELEASE_PROOF_INVALID", "unsupported additionalProperties schema")
        for child in node.get("properties", {}).values():
            supported(child)
        for key in ("items", "if", "then"):
            if key in node:
                supported(node[key])
        for child in node.get("allOf", []):
            supported(child)

    def equal(a, b):
        # Python treats True == 1; JSON Schema does not.
        return a == b and (isinstance(a, bool) == isinstance(b, bool))

    def matches(value, node):
        kind = node.get("type")
        checks = {"object": isinstance(value, dict), "array": isinstance(value, list),
                  "string": isinstance(value, str),
                  "integer": type(value) is int or (type(value) is float and value.is_integer()),
                  "boolean": type(value) is bool}
        if kind is not None and not checks[kind]:
            return False
        if "const" in node and not equal(value, node["const"]):
            return False
        if "enum" in node and not any(equal(value, x) for x in node["enum"]):
            return False
        if isinstance(value, dict):
            props = node.get("properties", {})
            if not set(node.get("required", [])).issubset(value):
                return False
            if node.get("additionalProperties") is False and set(value) - set(props):
                return False
            if any(not matches(value[k], v) for k, v in props.items() if k in value):
                return False
        if isinstance(value, list) and "items" in node:
            if any(not matches(item, node["items"]) for item in value):
                return False
        if isinstance(value, str):
            if len(value) < node.get("minLength", 0):
                return False
            if "pattern" in node and re.search(node["pattern"], value) is None:
                return False
        if type(value) in (int, float) and "minimum" in node and value < node["minimum"]:
            return False
        if any(not matches(value, child) for child in node.get("allOf", [])):
            return False
        if "if" in node and matches(value, node["if"]):
            return matches(value, node.get("then", {}))
        return True

    supported(schema)
    _require(matches(data, schema), "RELEASE_PROOF_INVALID", "receipt schema invalid")


def _codex_pytest_claim(root: Path) -> bool:
    """Use the hook's claim vocabulary, preserving negations and report-only mentions."""
    from governance_tools import session_end_hook as hook

    text = _path(root, TEXT).read_text(encoding="utf-8")
    checks = hook._parse_fields(text).get("CHECKS_RUN", "")
    # An explicit tester command can itself contain "test-results", which the
    # hook otherwise treats as an external report mention. Do not change the
    # hook's classification or ascribe a tool event to the controller.
    checks = re.sub(r"\bexternal tester (?=ran |executed |invoked )", "", checks, flags=re.I)
    return "pytest" in hook._extract_tool_names(" ".join(hook._execution_claims(checks)))


# CHECKS_RUN can name a report of a different format than latest.json.
# Preserve quoted names as a whole. For unquoted names, compare the actual
# path ending at each extension so spaces and additional dots are literal.
_CODEX_REPORT_MENTION = re.compile(
    r"""(["'`])([^"'`\r\n]+\.(?:xml|log|txt|out))\1"""
    r"""|\.(?:xml|log|txt|out)(?![\w/-]|\.\w)""", re.I,
)

_CODEX_CHECK_TOKEN = re.compile(
    r"""(?P<quote>["'\x60])(?P<quoted>[^\r\n]*?)(?P=quote)"""
    r"""|(?P<pytest>(?<![\w.-])pytest(?:\.exe)?)(?=$|[\s>|;"'\x60]|\.(?=\s|$))"""
    r"""|(?P<output>(?P<xml>(?<![\w-])--junit-?xml(?:=|[ \t]+|$))"""
    r"""|\|[ \t]*tee(?![\w-])[ \t]*(?:-a[ \t]+)?"""
    r"""|(?P<other_stream>(?<!\w)[2-6])?(?<!>)>>?(?![>&])[ \t]*)"""
    r"""(?:(?P<path_quote>["'\x60])(?P<quoted_path>[^\r\n]*?)(?P=path_quote)"""
    r"""|(?P<path>[^\s"'`<>|;&]+))?"""
    r"""|\|[ \t]*(?P<ps_sink>out-file|tee-object|set-content)(?=$|[\s<>|;&]|\.(?=\s|$))"""
    r"""(?P<ps_args>(?:"[^"\r\n]*"|'[^'\r\n]*'|(?!\.(?=\s|$))[^<>|;&\r\n])*)"""
    r"""|(?P<boundary>(?<![\s/.])\.(?=\s|$)|[;\r\n]|\|\|?|&&)""", re.I,
)


def _powershell_sink_path(sink: str, arguments: str) -> str:
    """Read one literal path from the supported PowerShell sink arguments."""
    try:
        args = iter(shlex.split(arguments, posix=False))
    except ValueError:
        return ""
    path_option = "-path" if sink == "set-content" else "-filepath"
    path = ""
    encoding_seen = False
    for arg in args:
        option = arg.casefold()
        if option == "-encoding" and sink == "out-file" and not encoding_seen:
            encoding = next(args, "")
            if not encoding or encoding.startswith("-"):
                return ""
            encoding_seen = True
            continue
        value = next(args, "") if option == path_option else arg
        if path or not value or value.startswith("-"):
            return ""
        if value.startswith("'"):
            path = value[1:-1]
        elif "$" not in value and "`" not in value:
            path = value.strip('"')
        if not path or any(char in path for char in "*?[]"):
            return ""
    return path


def _pytest_report_targets(checks: str) -> tuple[list[tuple[str, str]], str]:
    """Extract explicit shell targets and leave prose references for the normal matcher."""
    targets, prose = [], []
    in_pytest = False
    start = 0
    for token in _CODEX_CHECK_TOKEN.finditer(checks):
        if token["boundary"]:
            in_pytest = False
            continue
        if token["pytest"]:
            in_pytest = True
            continue
        if token["quoted"] is not None:
            nested, _ = _pytest_report_targets(token["quoted"])
            if not nested:
                in_pytest = in_pytest or token["quoted"].casefold() in {"pytest", "pytest.exe"}
                continue
            targets.extend(nested)
        elif in_pytest:
            kind = "junit-xml" if token["xml"] else "other-stream" if token["other_stream"] else "pytest-text"
            bare = token["path"] or ""
            if token["ps_sink"]:
                path = _powershell_sink_path(token["ps_sink"].casefold(), token["ps_args"])
            else:
                path = token["quoted_path"] if token["path_quote"] else bare.removesuffix(".")
            targets.append((kind, path))
            if bare.endswith("."):
                in_pytest = False
        else:
            continue
        prose.extend((checks[start:token.start()], " "))
        start = token.end()
    prose.append(checks[start:])
    return targets, "".join(prose)


def _matches_codex_report(checks: str, root: Path, report: Path, *, kind: str, suffixes: tuple[str, ...]) -> bool:
    targets, checks = _pytest_report_targets(checks)
    if targets:
        paths = [path for target_kind, path in targets if target_kind == kind]
        if not paths or any(not path for _, path in targets) or any((root / path).resolve() != report for path in paths):
            return False
    elif report.suffix.lower() not in suffixes:
        return False
    relative = report.relative_to(root)
    names = {relative.name, relative.as_posix()}
    start = 0
    for mention in _CODEX_REPORT_MENTION.finditer(checks):
        fragment = checks[start:mention.end()]
        start = mention.end()
        # Quotes and explicit introductions delimit the whole filename.
        # In ordinary prose a prefix can be skipped only if it contains no path.
        reference = re.split(r"\.\s+|[;\r\n]", fragment)[-1]
        marker = re.search(r"(?:^|\s)see\s+(.+)\Z", fragment, re.I)
        declared = mention[2] or (marker[1] if marker else None)
        if declared is not None:
            # A prose basename is shorthand for a referenced artifact. The
            # path in a command or a directory-qualified reference is exact.
            if "/" not in declared and Path(declared) == Path(relative.name):
                continue
            resolved = (root / declared).resolve()
            if not resolved.is_relative_to(root) or resolved != report:
                return False
        elif not any(re.fullmatch(r"(?:[^/]*[\s=(,;:\[])?" + re.escape(name), reference)
                     for name in names):
            return False
    return True


def _codex_test_inputs(lease: Lease, owner: dict, candidate: dict) -> _CodexTestInputs:
    """Check the owner's actual test report against the existing gate input."""
    from xml.etree.ElementTree import ParseError
    from governance_tools import gate_policy, quick_closeout, session_end_hook as hook
    from governance_tools.test_result_ingestor import ingest_pytest_text, ingest_test_results
    from runtime_hooks.core._canonical_closeout import _resolve_head_commit, _validate_candidate_schema

    root = _lease(lease)
    _require(_validate_candidate_schema(candidate)[0], "CODEX_CANDIDATE_BINDING_INVALID")
    refs = [_path(root, ref) for ref in candidate["artifacts_referenced"]]
    _require(all(p.exists() for p in refs), "CODEX_TEST_EVIDENCE_INVALID", "missing reference")
    clf = hook.classify_closeout(_path(root, TEXT), root)
    _require(clf["closeout_status"] == "valid" and clf["evidence_consistency"] == "consistent"
             and not clf["per_layer_results"]["inconsistencies"]
             and hook._assess_candidate_content_binding(clf["fields"], candidate)["status"] == "valid",
             "CODEX_CLOSEOUT_INCONSISTENT", clf["closeout_status"])
    latest = _path(root, hook._TEST_RESULT_ARTIFACT)
    policy = gate_policy.load_policy(project_root=root)
    try:
        artifact = gate_policy.classify_artifact(latest, policy)
        _require(not gate_policy.evaluate_gate(artifact, policy).blocked,
                 "CODEX_TEST_EVIDENCE_INVALID", "test-result gate blocked")
        summary, _, errors = quick_closeout._test_evidence(latest)
        _require(summary["passed"] > 0 and summary["failed"] == 0
                 and all(quick_closeout._COVERAGE_ERROR.fullmatch(e) for e in errors),
                 "CODEX_TEST_EVIDENCE_INVALID", "no passing result or unresolved errors")
        result = _json(latest)
        kind = result.get("source")
        _require(kind in ("junit-xml", "pytest-text"), "CODEX_TEST_EVIDENCE_INVALID", "test source")
        checks = clf["fields"]["CHECKS_RUN"].replace("\\", "/")
        suffixes = (".xml",) if kind == "junit-xml" else (".txt", ".log", ".out")
        reports = [p for p in refs if p.is_file() and _matches_codex_report(checks, root, p, kind=kind, suffixes=suffixes)]
        _require(len(reports) == 1,
                 "CODEX_TEST_EVIDENCE_INVALID", "reference the tester's matching report")
        report = reports[0]
        if kind == "pytest-text":
            # The generic ingestor does not count summary-only collection/setup errors.
            text = report.read_text(encoding="utf-8")
            # Ignore BOM and ANSI colors for diagnostic and summary detection.
            plain = re.sub(r"\ufeff|\x1b\[[0-9;:]*m", "", text).rstrip()
            errors = re.search(r"^[ =\t]*(?:\d+[ \t]+\w+,[ \t]*)*[1-9]\d*[ \t]+errors?\b",
                               plain, re.I | re.M)
            fatal = re.search(r"^[ \t]*(?:ERROR:|INTERNALERROR[>:]|ImportError while loading conftest\b)",
                              plain, re.I | re.M)
            summaries = list(re.finditer(
                r"^[ =\t]*(?:no tests ran|\d+ \w+(?:, \d+ \w+)*) in \d+(?:\.\d+)?s"
                r"(?: \(\d+:\d{2}:\d{2}\))?[ =\t]*$", plain, re.I | re.M,
            ))
            _require(not (errors or fatal) and len(summaries) == 1 and summaries[0].end() == len(plain),
                     "CODEX_TEST_EVIDENCE_INVALID", "expected one terminal pytest summary without errors")
            _require(ingest_pytest_text(summaries[0][0])["summary"] == result["summary"],
                     "CODEX_TEST_EVIDENCE_INVALID", "pytest summary counts differ from latest.json")
            ingested = ingest_pytest_text(text)
        else:
            ingested = ingest_test_results(report, kind)
        _require(_bytes(ingested) == _bytes(result),
                 "CODEX_TEST_EVIDENCE_INVALID", "test report differs from latest.json")
    except OwnershipError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, ParseError) as exc:
        raise OwnershipError("CODEX_TEST_EVIDENCE_INVALID", "cannot verify test results") from exc
    head = _resolve_head_commit(root)
    _require(bool(head), "CODEX_CLOSEOUT_INCONSISTENT", "HEAD unavailable")
    return _CodexTestInputs(owner["session_id"], owner["generation"], head, _digest(report), _digest(latest))


def _require_codex_test_proof(lease: Lease, o: dict, receipt: dict, *, sealed_gate_passed: bool = False) -> None:
    """Require direct test proof for Codex claims at publication and recovery."""
    root, sid = _lease(lease), o["session_id"]
    trigger = receipt["trigger_mode"]
    agent = receipt["agent_id"].strip().lower()
    direct = trigger in {"wrapper", "native_hook"}
    hook_passed = (receipt.get("hook_outcome") == {"ok": True, "gate_blocked": False, "errors": []}
                   and bool(receipt.get("linked_head_commit")))
    # Finalized diagnostic receipts retain their original digest-bound proof
    # regardless of trigger. Successful direct receipts still check the chain.
    if o["state"] == "RELEASED" and not (direct and hook_passed):
        return
    if lease.codex_test_inputs is not None:
        _require(direct and agent == "codex",
                 "RELEASE_PROOF_INVALID", "Codex closeout trigger changed")
    provider = (read_session_envelope(sid, root) or {}).get("provider")
    if (provider != "codex" and not (agent == "codex" and (direct or trigger == "unknown"))) or (
        receipt["entrypoint"] == "governance_tools.closeout_handoff"
        and _closeout_request_slot(root, sid).is_file()
    ):
        return
    if not _codex_pytest_claim(root):
        return
    _require(direct and provider == agent == "codex"
             and (hook_passed or (sealed_gate_passed and bool(receipt.get("linked_head_commit")))),
             "RELEASE_PROOF_INVALID", "Codex hook or identity")
    prepared = _json(_path(root, o["candidate_identity"]["relative_path"]))
    if o["state"] != "RELEASED":
        # A later task can legitimately replace HEAD and latest.json. Only a
        # still-pending publication or reconciliation depends on live inputs.
        # R2 stores the candidate and text digests, not the raw report or
        # latest.json digests. Re-ingesting a replacement pair on a new lease
        # cannot prove these are the bytes checked before reservation.
        _require(lease.codex_test_inputs is not None, "RELEASE_PROOF_INVALID",
                 "original test evidence unavailable after interruption; retain HOLD")
        inputs = _codex_test_inputs(lease, o, prepared)
        _require(inputs.head == receipt["linked_head_commit"] and lease.codex_test_inputs == inputs,
                 "RELEASE_PROOF_INVALID", "Codex closeout inputs changed")
    base = "artifacts/runtime/"
    canonical_path = _path(root, f"{base}closeouts/{sid}.json")
    runtime_path = _path(root, f"{base}candidates/{sid}.json")
    marker = _json(_path(root, f"{base}closeout-completions/{sid}.json"))
    _require(_completion(root, sid, verify_canonical=True)
             and marker.get("canonical_closeout_sha256") == _digest(canonical_path)
             and {runtime_path, canonical_path} <= {_path(root, p) for p in marker["required_artifacts"]},
             "RELEASE_PROOF_INVALID", "Codex completion chain")
    canonical, runtime = _json(canonical_path), _json(runtime_path)
    checks = runtime.get("checks")
    layers = checks.get("closeout_per_layer_results") if isinstance(checks, dict) else None
    _require(runtime.get("session_id") == canonical.get("session_id") == prepared.get("session_id") == sid
             and runtime.get("closed_at") and runtime["closed_at"] == canonical.get("closed_at")
             and canonical.get("closeout_status") == "valid"
             and canonical.get("evidence_summary") == {
                 k: prepared.get(k) for k in ("tools_used", "artifacts_referenced")}
             and all(canonical.get(k) == prepared.get(k) for k in ("task_intent", "work_summary", "open_risks"))
             and isinstance(layers, dict) and layers.get("inconsistencies") == []
             and checks.get("closeout_file") == str(_path(root, TEXT))
             and checks.get("closeout_pre_binding_status") == "eligible"
             and checks.get("closeout_status") == "valid"
             and checks.get("closeout_evidence_consistency") == "consistent",
             "RELEASE_PROOF_INVALID", "Codex runtime and canonical closeout disagree")


def publish_receipt(lease: Lease, receipt: dict) -> Path:
    _receipt_schema(receipt)
    o = _matching(lease, receipt.get("session_id", ""))
    _require(o["state"] == "HOLD" and o["hold_reason"] in {"closeout_pending", _CANONICAL_CLOSEOUT_MISMATCH},
             "RELEASE_PROOF_INVALID")
    _payloads(lease, o)
    blocked_recovery = (
        receipt.get("closeout_mode") == VSCODE_RECOVERY_MODE
        and receipt["hook_outcome"]["gate_blocked"] is True
        and receipt["exit_code"] > 0
    )
    # A blocked recovery can persist its outcome, but _receipt_proof still
    # requires exit 0 for both release and reconciliation.
    _require(receipt.get("schema_version") == "1.5"
             and (receipt.get("exit_code") == 0 or blocked_recovery)
             and receipt.get("r2_binding") == receipt_binding(o)
             and receipt.get("checksum_of_cleaned_path") == o["text_digest"]
             and receipt.get("closeout_artifact_path") == str(_path(lease.root, TEXT)), "RELEASE_PROOF_INVALID")
    path = _path(lease.root, _receipt_relative(o))
    _require(not path.exists(), "RELEASE_PROOF_INVALID", "receipt already exists")
    if o["hold_reason"] == _CANONICAL_CLOSEOUT_MISMATCH:
        _require(_completion(lease.root, o["session_id"], verify_canonical=True), "RELEASE_PROOF_INVALID")
    _require_codex_test_proof(lease, o, receipt)
    if lease.codex_test_inputs is not None:
        # Pin the exact prepared bytes in R2's existing digest slot before
        # publishing. A crash cannot turn this receipt into another trigger.
        _require(o["receipt_sha256"] is None, "RELEASE_PROOF_INVALID")
        o["receipt_sha256"] = hashlib.sha256(_bytes(receipt)).hexdigest()
        _publish(lease, AREA + "/owner.json", o, replace=True)
    return _publish(lease, _receipt_relative(o), receipt)


def _receipt_proof(lease: Lease, o: dict) -> str:
    _require(o["receipt_identity"] is not None, "RELEASE_PROOF_INVALID", "reserved receipt required")
    path = _path(lease.root, _receipt_relative(o))
    data = _json(path)
    _receipt_schema(data)
    _require(o["state"] == "RELEASED" or data.get("entrypoint") != _RECOVERY_ENTRYPOINT,
             "RELEASE_PROOF_INVALID", "recover-interruption required for an unfinished recovery")
    _require(data.get("schema_version") == "1.5" and data.get("exit_code") == 0
             and data.get("session_id") == o["session_id"]
             and data.get("r2_binding") == receipt_binding(o)
             and data.get("checksum_of_cleaned_path") == o["text_digest"]
             and data.get("closeout_artifact_path") == str(_path(lease.root, TEXT)), "RELEASE_PROOF_INVALID")
    sha = _digest(path)
    _require(o["receipt_sha256"] in (None, sha), "RELEASE_PROOF_INVALID")
    _require(_completion(lease.root, o["session_id"], verify_canonical=True),
             "RELEASE_PROOF_INVALID", "consumed session required")
    _require_codex_test_proof(lease, o, data)
    return sha


def _release_record(o: dict, sha: str) -> dict:
    return {**receipt_binding(o), "receipt_sha256": sha, "state": "RELEASED"}


def _read_recovery_file(root: Path, relative: str) -> bytes:
    rel = Path(relative)
    _require(not rel.anchor and bool(rel.parts) and ".." not in rel.parts
             and not any(":" in part or (os.name == "nt" and
                         _is_reserved_path(part))
                         for part in rel.parts),
             "RECOVERY_SOURCE_INVALID", "unsafe evidence path")
    path = root
    for part in rel.parts:
        path /= part
        info = path.lstat()
        _require(not stat.S_ISLNK(info.st_mode)
                 and not (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                 "RECOVERY_SOURCE_INVALID", "redirected evidence path")
    _require(stat.S_ISREG(info.st_mode), "RECOVERY_SOURCE_INVALID", "regular evidence file required")
    return path.read_bytes()


def _checkpoint_relative(owner: dict) -> str:
    return f'{AREA}/receipt-checkpoints/{owner["receipt_identity"]}.json'


def _interruption_artifacts(root: Path, owner: dict, marker: dict, receipt: dict) -> dict:
    sid = owner["session_id"]
    canonical = f"artifacts/runtime/closeouts/{sid}.json"
    names = marker.get("required_artifacts")
    _require(marker.get("session_id") == sid and isinstance(names, list)
             and all(isinstance(name, str) for name in names)
             and Path(canonical) in {Path(name) for name in names},
             "RECOVERY_SOURCE_INVALID", "completion artifact inventory")
    paths = [
        *names, TEXT, owner["candidate_identity"]["relative_path"],
        f"artifacts/runtime/sessions/{sid}/session-envelope.json",
    ]
    hashes = {Path(name).as_posix(): hashlib.sha256(_read_recovery_file(root, name)).hexdigest()
              for name in paths}
    # Other sessions may replace this worktree-wide file, but the next owner needs it to exist.
    hashes.pop("artifacts/governance/runtime_phase_summary.json", None)
    _require(hashes[canonical] == marker.get("canonical_closeout_sha256")
             and hashes[TEXT] == owner["text_digest"]
             and hashes[Path(owner["candidate_identity"]["relative_path"]).as_posix()]
             == owner["candidate_identity"]["sha256"],
             "RECOVERY_SOURCE_INVALID", "completion or prepared payload digest")
    daily = None
    if receipt["daily_memory_write_status"] in {"written", "already_present"}:
        path = Path(receipt["daily_memory_path"]).relative_to(root)
        _require(path.is_relative_to("memory"), "RECOVERY_SOURCE_INVALID", "daily memory path")
        _read_recovery_file(root, path.as_posix())
        # Bind the exact record so later legitimate appends do not invalidate it.
        from governance_tools.closeout_handoff import _daily_claim_proof

        daily = _daily_claim_proof(root, receipt)
    return {"artifact_sha256": hashes, "daily_record": daily}


def seal_interruption_checkpoint(lease: Lease, owner: dict, marker: dict, receipt: dict) -> str:
    """Write the recovery input before the marker can atomically point to it."""
    root = _lease(lease)
    _require(_matching(lease, owner["session_id"]) == owner, "RELEASE_PROOF_INVALID")
    _receipt_schema(receipt)
    record = {
        "completion": marker,
        "receipt": receipt,
        "artifacts": _interruption_artifacts(root, owner, marker, receipt),
        "codex_test_inputs": asdict(lease.codex_test_inputs) if lease.codex_test_inputs else None,
    }
    relative = _checkpoint_relative(owner)
    _publish(lease, relative, record)
    return hashlib.sha256(_bytes(record)).hexdigest()


def _recoverable_receipt(lease: Lease, owner: dict, published: bytes | None) -> dict:
    root, sid = _lease(lease), owner["session_id"]
    _require_unrequested(lease, sid)
    marker_path = f"artifacts/runtime/closeout-completions/{sid}.json"
    try:
        marker = json.loads(_read_recovery_file(root, marker_path))
    except FileNotFoundError as exc:
        raise OwnershipError("RECOVERY_SOURCE_MISSING", "completion marker not published") from exc
    _require(isinstance(marker, dict), "RECOVERY_SOURCE_INVALID", "completion marker")
    digest = marker.pop("receipt_checkpoint_sha256", None)
    _require(digest is not None, "RECOVERY_SOURCE_MISSING", "completion has no sealed checkpoint")
    try:
        raw = _read_recovery_file(root, _checkpoint_relative(owner))
    except FileNotFoundError as exc:
        raise OwnershipError("RECOVERY_SOURCE_MISSING", "sealed checkpoint unavailable") from exc
    _require(hashlib.sha256(raw).hexdigest() == digest,
             "RECOVERY_SOURCE_INVALID", "receipt checkpoint digest")
    record = json.loads(raw)
    _require(isinstance(record, dict) and set(record) == {"completion", "receipt", "artifacts", "codex_test_inputs"},
             "RECOVERY_SOURCE_INVALID", "receipt checkpoint shape")
    receipt = record["receipt"]
    _receipt_schema(receipt)
    _require(record["completion"] == marker
             and receipt.get("r2_binding") == receipt_binding(owner)
             and receipt["entrypoint"] == _RECOVERY_ENTRYPOINT
             and receipt.get("session_id") == sid
             and receipt["checksum_of_cleaned_path"] == owner["text_digest"]
             and receipt["closeout_artifact_path"] == str(root / TEXT),
             "RECOVERY_SOURCE_INVALID", "receipt checkpoint binding")
    if record["codex_test_inputs"] is not None:
        lease.codex_test_inputs = _CodexTestInputs(**record["codex_test_inputs"])
    if published is not None and published != _bytes(receipt):
        data = json.loads(published)
        _require(isinstance(data, dict) and data.get("entrypoint") != _RECOVERY_ENTRYPOINT
                 and all(data.get(key) == receipt.get(key) for key in
                         ("agent_id", "trigger_mode", "closeout_mode")),
                 "RECOVERY_SOURCE_INVALID", "published receipt conflicts with checkpoint identity")
    else:
        _require(receipt.get("hook_outcome", {}).get("gate_blocked") is False,
                 "RECOVERY_GATE_NOT_PASSED", "sealed gate outcome does not pass")
        _require(record["artifacts"] == _interruption_artifacts(root, owner, marker, receipt),
                 "RECOVERY_SOURCE_INVALID", "sealed artifact bytes changed")
    return receipt


def _verify_release(lease: Lease, o: dict) -> None:
    _payloads(lease, o)
    sha = _receipt_proof(lease, o)
    release = _json(_path(lease.root, f'{AREA}/releases/{o["generation"]}.json'))
    _require(release == _release_record(o, sha), "RELEASE_PROOF_INVALID")


def finalize_release(lease: Lease, receipt: Path) -> dict:
    o = _owner(lease)
    _require(o is not None and o["state"] == "HOLD"
             and o["hold_reason"] in {"closeout_pending", "failed", _CANONICAL_CLOSEOUT_MISMATCH},
             "RELEASE_PROOF_INVALID")
    _require(receipt == _path(lease.root, _receipt_relative(o)), "RELEASE_PROOF_INVALID")
    _require_closeout_attested(lease, o)
    _payloads(lease, o)
    try:
        sha = _receipt_proof(lease, o)
    except _CanonicalCloseoutMismatch:
        # Restore the exact accepted bytes from a trusted copy, then run reconcile-release
        # with the same session, generation and reserved receipt. Without a trusted copy,
        # no existing command can rebuild the accepted bytes.
        if o["hold_reason"] != _CANONICAL_CLOSEOUT_MISMATCH:
            o["hold_reason"] = _CANONICAL_CLOSEOUT_MISMATCH
            _publish(lease, AREA + "/owner.json", o, replace=True)
        raise
    return _finish_release(lease, o, sha)


def _finish_release(lease: Lease, o: dict, sha: str) -> dict:
    _publish(lease, f'{AREA}/releases/{o["generation"]}.json', _release_record(o, sha))
    o.update(state="RELEASED", hold_reason=None, receipt_sha256=sha)
    _publish(lease, AREA + "/owner.json", o, replace=True)
    return o


def reconcile_release(consumer_root: Path, session_id: str, generation: int, receipt_identity: str) -> dict:
    with execution_exclusion(consumer_root) as lease:
        o = _matching(lease, session_id, generation)
        _require(o["receipt_identity"] == receipt_identity, "RELEASE_PROOF_INVALID")
        if o["state"] == "RELEASED":
            _verify_release(lease, o)
            return {"status": "ALREADY_RELEASED", "generation": generation}
        result = finalize_release(lease, _path(lease.root, _receipt_relative(o)))
        return {"status": result["state"], "generation": generation}


def recover_interruption(consumer_root: Path, session_id: str, generation: int, receipt_identity: str) -> dict:
    with execution_exclusion(consumer_root, create=False) as lease:
        o = _matching(lease, session_id, generation)
        _require(o["receipt_identity"] is not None and o["receipt_identity"] == receipt_identity
                 and (o["state"] == "RELEASED" or o["hold_reason"] in
                      {"closeout_pending", _CANONICAL_CLOSEOUT_MISMATCH}),
                 "RELEASE_PROOF_INVALID", "exact interrupted reservation required")
        relative = _receipt_relative(o)
        release = f"{AREA}/releases/{generation}.json"
        if o["state"] == "RELEASED":
            try:
                published = _read_recovery_file(lease.root, relative)
                _recoverable_receipt(lease, o, published)
                _read_recovery_file(lease.root, release)
                _verify_release(lease, o)
            except (ValueError, OSError, RecursionError) as exc:
                raise OwnershipError("RELEASED_PROOF_INVALID", str(exc)) from exc
            return {"status": "ALREADY_RELEASED", "generation": generation}
        try:
            published = _read_recovery_file(lease.root, relative)
        except FileNotFoundError:
            published = None
        recovered = _recoverable_receipt(lease, o, published)
        _require_closeout_attested(lease, o)
        exact = _bytes(recovered)
        if published is None or published == exact:
            # A missing receipt may have an earlier normal publication's reserved
            # digest (Codex). This independently sealed recovery receipt supersedes
            # that intent only when the normal receipt did not become visible.
            _require_codex_test_proof(lease, o, recovered, sealed_gate_passed=True)
            sha = hashlib.sha256(exact).hexdigest()
        else:
            _payloads(lease, o)
            sha = _receipt_proof(lease, o)
        try:
            existing_release = _read_recovery_file(lease.root, release)
        except FileNotFoundError:
            pass
        else:
            _require(published is not None and existing_release == _bytes(_release_record(o, sha)),
                     "RELEASE_PROOF_INVALID", "conflicting release record")
        if published is None:
            _publish(lease, relative, recovered)
        _finish_release(lease, o, sha)
        return {"status": "RELEASED", "generation": generation}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["reconcile-release", "recover-interruption"])
    parser.add_argument("--consumer-root", required=True, type=Path)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--generation", required=True, type=int)
    parser.add_argument("--receipt-identity", required=True)
    args = parser.parse_args()
    recover = args.operation == "recover-interruption"
    operation = recover_interruption if recover else reconcile_release
    try:
        print(json.dumps(operation(args.consumer_root, args.session_id,
                                   args.generation, args.receipt_identity)))
        return 0
    except (ValueError, OSError) as exc:
        result = {"ok": False, "error": str(exc)}
        if recover:
            result["status"] = ("RELEASED_PROOF_INVALID" if isinstance(exc, OwnershipError)
                                and exc.code == "RELEASED_PROOF_INVALID" else "HOLD")
        print(json.dumps(result))
        return 1


if __name__ == "__main__":
    # Proof readers import this module by its package name and share its leases.
    from governance_tools.shared_closeout_ownership import main as package_main

    raise SystemExit(package_main())
