"""Explicit durable handoff core with versioned transcript providers.

No background transport or timeout guarantee is provided by this core.
All cooperating state transitions use R2 OS exclusion. Local filesystem/Git
identity is a correctness boundary, not protection from hostile local writers.
"""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import uuid

from governance_tools import shared_closeout_ownership as r2
from governance_tools.prepare_closeout_candidate import (
    framework_binding_identity, gate_policy_binding_identity,
    inherited_git_overrides, validate_framework_binding, _git,
)
from runtime_hooks.core._bound_session_start import git_toplevel

ENTRYPOINT = "governance_tools.closeout_handoff"
ORIGIN = "deferred_handoff"
FRAMEWORK = Path(__file__).resolve().parents[1]
# The shared native publisher does not pass a provider to preflight. Only
# Claude opts in for the duration of its call. Request validation separately
# pins the provider during consumption and replay.
_CLAUDE_PUBLICATION_ROOT = ContextVar("claude_publication_root", default=None)
AREA = "artifacts/runtime/closeout-requests"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_BINDING = {"consumer_root", "session_id", "envelope_sha256", "generation",
            "candidate_identity", "text_digest", "framework", "native_event", "transcript"}
_REF = {"session_id", "immutable_locator", "sha256", "retention_contract",
        "retention_version", "readable_after_hook", "source_kind"}

# Each request version pins exactly one publisher and one event provider, so a
# new provider cannot be admitted by relaxing an existing version's checks. A
# Claude request cannot claim codex, and a codex request cannot claim claude.
CLAUDE_SOURCE_KIND = "claude_sessionend_observed_snapshot"
CLAUDE_PUBLISHER = "claude-publisher-v1"
GEMINI_SOURCE_KIND = "gemini_sessionend_observed_snapshot"
GEMINI_PUBLISHER = "gemini-publisher-v1"
_VERSIONS = {"1.0": ("core-v1-fixture", "codex"),
             "1.1": ("native-publisher-v1", "codex"),
             "1.2": (CLAUDE_PUBLISHER, "claude"),
             "1.3": (GEMINI_PUBLISHER, "gemini")}

# Which session-envelope providers each event provider may bind. Each provider
# may bind only its own SessionStart's envelope.
#
# Owner decision, 2026-10-24 (#242): provider identity is isolated. Sharing the
# closeout core does not make identities shareable, so Codex must not close out
# work whose session identity Copilot or Claude established. An earlier revision
# mapped codex to None to "preserve legacy envelopes whose provider is unknown";
# that premise was false — _live calls r2._identity first, which requires schema
# 1.1, and a 1.1 envelope's provider is always a key of
# _ROOT_BOUND_SOURCE_BY_PROVIDER — so the exemption protected nothing while
# removing the check for both codex request versions.
#
# github-copilot-vscode is deliberately absent. There is no evidence that
# Copilot must use the codex request path; if it ever does, that needs its own
# verification and authorization rather than a pre-widened boundary.
#
# A provider with no entry here is REJECTED. There is no default-allow branch,
# so adding a provider to _VERSIONS without adding it here fails closed.
_ENVELOPE_PROVIDERS = {"codex": frozenset({"codex"}),
                       "claude": frozenset({"claude"}),
                       "gemini": frozenset({"gemini"})}


def provider_class_for(schema_version):
    """The one transcript provider class a request version may be read with.

    Single source for the correspondence. Callers outside this module must use
    it instead of keeping their own copy, which is how closeout_status came to
    read a 1.2 request with the fixture provider.
    """
    _require(schema_version in _VERSIONS, "UNKNOWN_REQUEST_VERSION")
    return {"1.0": FixtureTranscriptProvider, "1.1": NativeTranscriptProvider,
            "1.2": ClaudeTranscriptProvider, "1.3": GeminiTranscriptProvider}[schema_version]


class HandoffError(ValueError):
    pass


def _require(condition, message):
    if not condition:
        raise HandoffError(message)


def canonical_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _keys(value, keys):
    _require(type(value) is dict and set(value) == set(keys), "INVALID_SCHEMA: fields")


def _string(value):
    _require(type(value) is str and bool(value) and all(ord(c) >= 32 for c in value),
             "INVALID_SCHEMA: string")


def _hash(value):
    _require(type(value) is str and bool(_SHA.fullmatch(value)), "INVALID_SCHEMA: digest")


def _relative(value):
    _string(value)
    path = Path(value)
    _require(not path.is_absolute() and not path.drive and ".." not in path.parts
             and path.as_posix() == value and value not in {"", "."}, "UNSAFE_PATH")


def _decode(data):
    def pairs(items):
        result = {}
        for k, v in items:
            _require(k not in result, "INVALID_SCHEMA: duplicate key")
            result[k] = v
        return result
    try:
        obj = json.loads(data, object_pairs_hook=pairs)
        _require(canonical_bytes(obj) == data, "NONCANONICAL_BYTES")
        return obj
    except (ValueError, TypeError, UnicodeError) as exc:
        raise HandoffError("INVALID_CANONICAL_JSON") from exc


def _read(path):
    try:
        return _decode(path.read_bytes())
    except OSError as exc:
        raise HandoffError("MISSING_PROOF: " + str(path)) from exc


def _sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _publish(lease, relative, value, *, replace=False):
    """Full temp + fsync + atomic no-clobber link. Keep failed temps as evidence.

    Windows file fsync/link/read-back is process-crash qualified by tests; this
    does not claim sudden-power-loss durability on every Windows filesystem.
    """
    root = r2._lease(lease)
    path = r2._path(root, relative)
    data = canonical_bytes(value)
    if path.exists() and not replace:
        _require(path.read_bytes() == data, "PUBLICATION_CONFLICT")
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    _sync_directory(path.parent.parent)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    with temp.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    r2._path(root, relative)
    if replace:
        os.replace(temp, path)
    else:
        try:
            os.link(temp, path)  # Atomic create-if-absent, never os.replace(request).
        except FileExistsError:
            _require(path.read_bytes() == data, "PUBLICATION_CONFLICT")
    _sync_directory(path.parent)
    _require(path.read_bytes() == data, "PUBLISH_UNCONFIRMED")
    temp.unlink(missing_ok=True)
    _sync_directory(path.parent)
    return path


def _validate_ref(ref, sid):
    _keys(ref, _REF)
    _require(ref["session_id"] == sid and ref["retention_contract"] == "fixture-retained-transcript"
             and ref["retention_version"] == "1.0" and ref["source_kind"] == "fixture"
             and ref["readable_after_hook"] is True, "TRANSCRIPT_RETENTION_UNQUALIFIED")
    _hash(ref["sha256"])
    _relative(ref["immutable_locator"])
    expected = f'artifacts/runtime/handoff-transcript-fixtures/{sid}/{ref["sha256"]}.jsonl'
    _require(ref["immutable_locator"] == expected, "TRANSCRIPT_IDENTITY_MISMATCH")


class FixtureTranscriptProvider:
    """A test-owned retention manifest, never a native retention provider.

    The independently pre-established manifest binds consumer, session and bytes.
    Providing readable_after_hook=True alone is deliberately insufficient.
    Tests own its retention lifecycle; arbitrary local tampering is rejected.
    """
    def __init__(self, consumer_root: Path):
        self.root = Path(consumer_root).resolve()

    def validate(self, root, ref):
        _require(root == self.root, "TRANSCRIPT_ROOT_MISMATCH")
        sid = ref["session_id"]
        _validate_ref(ref, sid)
        manifest = _read(r2._path(root, f"artifacts/runtime/handoff-transcript-fixtures/{sid}/manifest.json"))
        _require(manifest == {"consumer_root": str(root), "transcript": ref},
                 "TRANSCRIPT_RETENTION_UNQUALIFIED")
        path = r2._path(root, ref["immutable_locator"])
        _require(r2._digest(path) == ref["sha256"], "TRANSCRIPT_BYTES_MISMATCH")
        records = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
        _require(records and records[0].get("type") == "session_meta"
                 and records[0].get("payload", {}).get("id") == sid,
                 "TRANSCRIPT_SESSION_MISMATCH")
        return path


MAX_SNAPSHOT_BYTES = 128 * 1024 * 1024
NATIVE_AREA = "artifacts/runtime/handoff-transcripts"
AUTHORITY = dict(source_semantics="sessionend_observed_snapshot",
                 completeness="unqualified", decision_authority="none")
_NATIVE_REF = _REF | {"schema_version", "size_bytes", "manifest_locator",
                       "manifest_sha256", "ref_locator", *AUTHORITY}


def _validate_snapshot_ref(ref, sid, source_kind):
    """Shared owned-snapshot ref rules; only source_kind differs per provider."""
    _keys(ref, _NATIVE_REF)
    _require(type(sid) is str and bool(r2._ID.fullmatch(sid)), "INVALID_SESSION")
    _require(ref["schema_version"] == "1.0" and ref["session_id"] == sid
             and ref["source_kind"] == source_kind
             and ref["retention_contract"] == "owned-sessionend-snapshot"
             and ref["retention_version"] == "1.0" and ref["readable_after_hook"] is True,
             "INVALID_NATIVE_REF")
    _require(all(ref[k] == v for k, v in AUTHORITY.items()), "INVALID_SNAPSHOT_AUTHORITY")
    _require(type(ref["size_bytes"]) is int and 0 <= ref["size_bytes"] <= MAX_SNAPSHOT_BYTES,
             "INVALID_SNAPSHOT_SIZE")
    _hash(ref["sha256"])
    _hash(ref["manifest_sha256"])
    base = f"{NATIVE_AREA}/{sid}"
    for key, expected in {
        "immutable_locator": f'{base}/snapshots/{ref["sha256"]}.jsonl',
        "manifest_locator": f'{base}/manifests/{ref["manifest_sha256"]}.json',
        "ref_locator": f'{base}/refs/{ref["manifest_sha256"]}.json',
    }.items():
        _relative(ref[key])
        _require(ref[key] == expected, "TRANSCRIPT_IDENTITY_MISMATCH")


def _validate_native_ref(ref, sid):
    _validate_snapshot_ref(ref, sid, "codex_sessionend_observed_snapshot")


def _validate_claude_ref(ref, sid):
    _validate_snapshot_ref(ref, sid, CLAUDE_SOURCE_KIND)


def _validate_gemini_ref(ref, sid):
    _validate_snapshot_ref(ref, sid, GEMINI_SOURCE_KIND)


def _read_native_metadata(path, limit=131072):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    _require(len(data) <= limit, "NATIVE_METADATA_TOO_LARGE")
    return data


def _validate_native_snapshot(path, sid, root, check):
    # Supported JSONL identity only. No last-record/completeness heuristic.
    with path.open("rb") as stream:
        total = 0
        first = True
        while line := stream.readline(MAX_SNAPSHOT_BYTES + 1):
            check()
            total += len(line)
            _require(total <= MAX_SNAPSHOT_BYTES, "SNAPSHOT_CAP_EXCEEDED")
            if not line.strip():
                continue
            record = json.loads(line)
            if first:
                _require(type(record) is dict and type(record.get("payload")) is dict
                         and record.get("type") == "session_meta"
                         and record.get("payload", {}).get("id") == sid
                         and _same_worktree_root(record.get("payload", {}).get("cwd"), root), "TRANSCRIPT_SESSION_MISMATCH")
                first = False
        _require(not first, "EMPTY_TRANSCRIPT")


class NativeTranscriptProvider:
    """Owned observed bytes; neither completeness nor anti-forgery authority."""

    def __init__(self, consumer_root, *, check=lambda: None):
        self.root = Path(consumer_root).resolve()
        self.check = check

    def validate(self, root, ref):
        self.check()
        _require(root == self.root, "TRANSCRIPT_ROOT_MISMATCH")
        _validate_native_ref(ref, ref["session_id"])
        _require(_decode(_read_native_metadata(r2._path(root, ref["ref_locator"]))) == ref, "REF_BYTES_MISMATCH")
        data = _read_native_metadata(r2._path(root, ref["manifest_locator"]))
        _require(_sha(data) == ref["manifest_sha256"], "MANIFEST_HASH_MISMATCH")
        m = _decode(data)
        _keys(m, {"schema_version", "provider", "provider_version", "binding", "snapshot",
                  "source", "native_payload", "captured_at", "platform", *AUTHORITY})
        _require(m["schema_version"] == "1.0" and m["provider"] == "owned-sessionend-snapshot"
                 and m["provider_version"] == "1.0"
                 and all(m[k] == v for k, v in AUTHORITY.items()), "INVALID_MANIFEST")
        _keys(m["binding"], _BINDING - {"transcript"})
        # Reuse strict request binding validation even for an orphan ref.
        bound = {**m["binding"], "transcript": ref}
        _validate_request(dict(schema_version="1.1", binding=bound,
                               request_id=_sha(canonical_bytes(bound)),
                               publication=dict(first_published_at=m["captured_at"],
                                                publisher_version="native-publisher-v1")), root)
        _require(m["binding"]["session_id"] == ref["session_id"]
                 and m["binding"]["consumer_root"] == str(root), "MANIFEST_BINDING_MISMATCH")
        _require(m["snapshot"] == {k: ref[k] for k in ("immutable_locator", "sha256", "size_bytes")},
                 "SNAPSHOT_BINDING_MISMATCH")
        _keys(m["source"], {"path", "before", "after"})
        _require(m["source"]["before"] == m["source"]["after"], "SNAPSHOT_UNSTABLE")
        _keys(m["source"]["before"], {"dev", "ino", "size", "mtime_ns", "ctime_ns"})
        _require(all(type(v) is int for v in m["source"]["before"].values())
                 and m["source"]["before"]["size"] == ref["size_bytes"], "INVALID_SOURCE_STAT")
        payload = m["native_payload"]
        _require(type(payload) is dict and payload.get("hook_event_name") == "SessionEnd"
                 and payload.get("session_id") == ref["session_id"]
                 and payload.get("reason") == m["binding"]["native_event"]["reason"]
                 and _same_worktree_root(payload.get("cwd"), root)
                 and payload.get("transcript_path") == m["source"]["path"],
                 "INVALID_NATIVE_PAYLOAD")
        _require(datetime.fromisoformat(m["captured_at"]).tzinfo is not None, "INVALID_TIMESTAMP")
        _keys(m["platform"], {"os", "python", "codex_version"})
        for value in m["platform"].values():
            _string(value)
        path = r2._path(root, ref["immutable_locator"])
        _require(path.stat().st_size == ref["size_bytes"], "TRANSCRIPT_BYTES_MISMATCH")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                self.check()
                digest.update(chunk)
        _require(digest.hexdigest() == ref["sha256"], "TRANSCRIPT_BYTES_MISMATCH")
        _validate_native_snapshot(path, ref["session_id"], root, self.check)
        self.manifest = m
        self.check()
        return path


def _same_worktree_root(cwd, root):
    """A cwd may be a subdirectory of the expected Git worktree root.

    The rule SessionStart binding applies (git_toplevel), so start and
    closeout cannot disagree. A nested repository or submodule has its own
    worktree root and does not match, unlike a lexical "path under root" test.
    A cwd that no longer exists fails closed. Callers keep the raw cwd as
    evidence; only this comparison resolves it.
    """
    try:
        return type(cwd) is str and git_toplevel(cwd) == Path(root)
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def _registered_framework_root(root):
    """The consumer's one registered governance framework submodule, or None.

    Reuses _framework_identity, so the full binding check applies: exactly one
    submodule registration, a committed gitlink, checkout HEAD equal to the
    gitlink, a clean checkout, and the lock's adopted_commit equal to the
    gitlink. Anything short of that is None and the caller fails closed.
    """
    try:
        identity = _framework_identity(root)
        if identity.get("layout") == "self_hosted":
            return None
        return (Path(root) / identity["relative_path"]).resolve(strict=True)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        return None


def _transcript_cwd_in_consumer(cwd, root, framework_root):
    """A transcript cwd belongs to this consumer's work (#233 follow-up).

    Accepted: the consumer's own worktree root and its subdirectories, as in
    _same_worktree_root; and the consumer's registered framework submodule and
    its subdirectories, because agents are told to run the governance tools
    from that checkout. Any other nested repository, submodule or worktree,
    and any path outside the consumer, is still rejected. This widens only what
    a transcript may name: SessionStart binding, the SessionEnd payload cwd,
    ownership, receipts and release proof keep _same_worktree_root, and a cwd
    in the framework grants no right to change the framework.
    """
    try:
        if type(cwd) is not str:
            return False
        top = git_toplevel(cwd)
    except (ValueError, OSError, subprocess.SubprocessError):
        return False
    return top == Path(root) or (framework_root is not None and top == framework_root)


def _validate_claude_snapshot(path, sid, root, check):
    # Claude's transcript opens with a queue-operation record carrying a
    # top-level sessionId, and cwd appears on later records. Supported JSONL
    # identity only; no last-record or completeness heuristic, and the absence
    # of a session_meta header is not treated as a defect.
    checked_cwds = {}
    framework_root = None
    framework_checked = False
    with path.open("rb") as stream:
        total = 0
        first = True
        seen_cwd = False
        while line := stream.readline(MAX_SNAPSHOT_BYTES + 1):
            check()
            total += len(line)
            _require(total <= MAX_SNAPSHOT_BYTES, "SNAPSHOT_CAP_EXCEEDED")
            if not line.strip():
                continue
            record = json.loads(line)
            _require(type(record) is dict, "TRANSCRIPT_SESSION_MISMATCH")
            if first:
                _require(record.get("sessionId") == sid, "TRANSCRIPT_SESSION_MISMATCH")
                first = False
            # Every session id the transcript names must be this session, and
            # every cwd it names must sit in this consumer's worktree or its
            # registered framework submodule.
            if "sessionId" in record:
                _require(record["sessionId"] == sid, "TRANSCRIPT_SESSION_MISMATCH")
            if "cwd" in record:
                cwd = record["cwd"]
                _require(type(cwd) is str and cwd.strip(), "TRANSCRIPT_SESSION_MISMATCH")
                if cwd not in checked_cwds:
                    allowed = _same_worktree_root(cwd, root)
                    if not allowed:
                        # Resolved only when needed, once per snapshot.
                        if not framework_checked:
                            framework_root = _registered_framework_root(root)
                            framework_checked = True
                        allowed = _transcript_cwd_in_consumer(cwd, root, framework_root)
                    checked_cwds[cwd] = allowed
                _require(checked_cwds[cwd], "TRANSCRIPT_SESSION_MISMATCH")
                seen_cwd = True
        _require(not first, "EMPTY_TRANSCRIPT")
        _require(seen_cwd, "TRANSCRIPT_SESSION_MISMATCH")


class ClaudeTranscriptProvider:
    """Owned observed Claude bytes; same strictness as the native provider.

    Only the transcript's record shape, the platform key and the cwd rule
    differ: Claude's cwd may be any directory of the consumer's own worktree
    (_same_worktree_root), as may Codex's. Session, candidate,
    envelope, manifest and byte binding are validated by the same rules, so
    this path is never admitted on weaker evidence.
    """

    def __init__(self, consumer_root, *, check=lambda: None):
        self.root = Path(consumer_root).resolve()
        self.check = check

    def validate(self, root, ref):
        self.check()
        _require(root == self.root, "TRANSCRIPT_ROOT_MISMATCH")
        _validate_claude_ref(ref, ref["session_id"])
        _require(_decode(_read_native_metadata(r2._path(root, ref["ref_locator"]))) == ref, "REF_BYTES_MISMATCH")
        data = _read_native_metadata(r2._path(root, ref["manifest_locator"]))
        _require(_sha(data) == ref["manifest_sha256"], "MANIFEST_HASH_MISMATCH")
        m = _decode(data)
        _keys(m, {"schema_version", "provider", "provider_version", "binding", "snapshot",
                  "source", "native_payload", "captured_at", "platform", *AUTHORITY})
        _require(m["schema_version"] == "1.0" and m["provider"] == "owned-sessionend-snapshot"
                 and m["provider_version"] == "1.0"
                 and all(m[k] == v for k, v in AUTHORITY.items()), "INVALID_MANIFEST")
        _keys(m["binding"], _BINDING - {"transcript"})
        bound = {**m["binding"], "transcript": ref}
        _validate_request(dict(schema_version="1.2", binding=bound,
                               request_id=_sha(canonical_bytes(bound)),
                               publication=dict(first_published_at=m["captured_at"],
                                                publisher_version=CLAUDE_PUBLISHER)), root)
        _require(m["binding"]["session_id"] == ref["session_id"]
                 and m["binding"]["consumer_root"] == str(root), "MANIFEST_BINDING_MISMATCH")
        _require(m["snapshot"] == {k: ref[k] for k in ("immutable_locator", "sha256", "size_bytes")},
                 "SNAPSHOT_BINDING_MISMATCH")
        _keys(m["source"], {"path", "before", "after"})
        _require(m["source"]["before"] == m["source"]["after"], "SNAPSHOT_UNSTABLE")
        _keys(m["source"]["before"], {"dev", "ino", "size", "mtime_ns", "ctime_ns"})
        _require(all(type(v) is int for v in m["source"]["before"].values())
                 and m["source"]["before"]["size"] == ref["size_bytes"], "INVALID_SOURCE_STAT")
        payload = m["native_payload"]
        _require(type(payload) is dict and payload.get("hook_event_name") == "SessionEnd"
                 and payload.get("session_id") == ref["session_id"]
                 and payload.get("reason") == m["binding"]["native_event"]["reason"]
                 and _same_worktree_root(payload.get("cwd"), root)
                 and payload.get("transcript_path") == m["source"]["path"],
                 "INVALID_NATIVE_PAYLOAD")
        _require(datetime.fromisoformat(m["captured_at"]).tzinfo is not None, "INVALID_TIMESTAMP")
        _keys(m["platform"], {"os", "python", "claude_version"})
        for value in m["platform"].values():
            _string(value)
        path = r2._path(root, ref["immutable_locator"])
        _require(path.stat().st_size == ref["size_bytes"], "TRANSCRIPT_BYTES_MISMATCH")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                self.check()
                digest.update(chunk)
        _require(digest.hexdigest() == ref["sha256"], "TRANSCRIPT_BYTES_MISMATCH")
        _validate_claude_snapshot(path, ref["session_id"], root, self.check)
        self.manifest = m
        self.check()
        return path


_MAX_SQLITE_INT = (1 << 63) - 1


def _same_root_dir(cwd, root):
    """Gemini CLI loads project hooks from the launch directory, which must be root itself."""
    try:
        return (type(cwd) is str and bool(cwd.strip())
                and Path(cwd).resolve(strict=True) == Path(root)
                and git_toplevel(cwd) == Path(root))
    except (ValueError, OSError, subprocess.SubprocessError):
        return False


def _candidate_project_hashes(target_dir: Path, extra_spellings: tuple[str, ...] = ()) -> set[str]:
    """Hashes for path spellings that refer to the exact same directory on this filesystem."""
    resolved = target_dir.resolve(strict=True)
    target_stat = os.stat(resolved)
    raw = str(resolved)
    candidates = {raw, resolved.as_posix()}
    for spelling in extra_spellings:
        if type(spelling) is str and spelling.strip():
            candidates.add(spelling)
            candidates.add(spelling.replace("\\", "/"))
            if os.name == "nt":
                candidates.add(spelling.replace("/", "\\"))
    if os.name == "nt":
        candidates.add(raw.replace("/", "\\"))
        for item in list(candidates):
            if len(item) >= 2 and item[1] == ":":
                candidates.add(item[0].upper() + item[1:])
                candidates.add(item[0].lower() + item[1:])
    verified = set()
    for item in candidates:
        try:
            if os.path.samestat(os.stat(item), target_stat):
                verified.add(hashlib.sha256(item.encode("utf-8")).hexdigest())
        except OSError:
            continue
    return verified


def _verified_gemini_origin_cwds(root: Path, sid: str, observed_cwd: str | None = None) -> tuple[str, ...]:
    spellings: list[str] = []
    if isinstance(observed_cwd, str) and _same_root_dir(observed_cwd, root):
        spellings.append(observed_cwd)
    try:
        origin_path = r2._path(root, f"artifacts/runtime/gemini-session-origins/{sid}.json")
        if origin_path.is_file():
            data = json.loads(_read_native_metadata(origin_path).decode("utf-8"))
            if (isinstance(data, dict) and data.get("session_id") == sid
                    and data.get("provider") == "gemini"
                    and data.get("consumer_root") == str(root)):
                launch_cwd = data.get("launch_cwd")
                if isinstance(launch_cwd, str) and _same_root_dir(launch_cwd, root):
                    spellings.append(launch_cwd)
    except (OSError, ValueError, HandoffError, r2.OwnershipError):
        pass
    return tuple(spellings)


def _valid_sqlite_utf8_text(value) -> bool:
    if value is None:
        return True
    if type(value) is not str:
        return True
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True


def _valid_gemini_token_int(value) -> bool:
    return type(value) is int and 0 <= value <= _MAX_SQLITE_INT


def _validate_gemini_tokens_dict(tokens) -> bool:
    if tokens is None:
        return True
    if type(tokens) is not dict:
        return False
    raw_in = tokens.get("input")
    raw_out = tokens.get("output")
    raw_cached = tokens.get("cached")
    if raw_in is not None and not _valid_gemini_token_int(raw_in):
        return False
    if raw_out is not None and not _valid_gemini_token_int(raw_out):
        return False
    if raw_cached is not None:
        if not _valid_gemini_token_int(raw_cached):
            return False
        if raw_in is not None and raw_cached > raw_in:
            return False
    return True


def _validate_gemini_snapshot(path, sid, root, check, *, observed_cwd=None):
    # Gemini CLI's .jsonl transcript opens with an initial metadata record
    # carrying top-level sessionId and projectHash (SHA-256 of the project
    # root), plus optional directories / cwd fields and $set metadata updates.
    checked_cwds = {}
    framework_root = None
    framework_checked = False
    origin_cwds = _verified_gemini_origin_cwds(Path(root), sid, observed_cwd)
    allowed_hashes = _candidate_project_hashes(Path(root), extra_spellings=origin_cwds)
    project_hash = None

    def check_workspace_dir(cwd):
        nonlocal framework_root, framework_checked
        _require(type(cwd) is str and bool(cwd.strip()), "TRANSCRIPT_SESSION_MISMATCH")
        if cwd not in checked_cwds:
            allowed = _same_worktree_root(cwd, root)
            if not allowed:
                if not framework_checked:
                    framework_root = _registered_framework_root(root)
                    framework_checked = True
                allowed = _transcript_cwd_in_consumer(cwd, root, framework_root)
            checked_cwds[cwd] = allowed
        _require(checked_cwds[cwd], "TRANSCRIPT_SESSION_MISMATCH")

    def check_metadata_fields(obj):
        if "sessionId" in obj:
            _require(obj["sessionId"] == sid, "TRANSCRIPT_SESSION_MISMATCH")
        if "projectHash" in obj:
            _require(obj["projectHash"] == project_hash, "TRANSCRIPT_SESSION_MISMATCH")
        if "cwd" in obj:
            check_workspace_dir(obj["cwd"])
        if "directories" in obj and obj["directories"] is not None:
            dirs = obj["directories"]
            _require(type(dirs) is list and bool(dirs), "TRANSCRIPT_SESSION_MISMATCH")
            for d in dirs:
                check_workspace_dir(d)

    with path.open("rb") as stream:
        total = 0
        first = True
        seen_ingestable_gemini = False
        while line := stream.readline(MAX_SNAPSHOT_BYTES + 1):
            check()
            total += len(line)
            _require(total <= MAX_SNAPSHOT_BYTES, "SNAPSHOT_CAP_EXCEEDED")
            if not line.strip():
                continue
            record = json.loads(line)
            _require(type(record) is dict, "TRANSCRIPT_SESSION_MISMATCH")
            if first:
                _require(record.get("sessionId") == sid, "TRANSCRIPT_SESSION_MISMATCH")
                project_hash = record.get("projectHash")
                _require(type(project_hash) is str and bool(_SHA.fullmatch(project_hash)),
                         "TRANSCRIPT_SESSION_MISMATCH")
                first = False
            check_metadata_fields(record)
            if "$set" in record:
                _require(type(record["$set"]) is dict, "TRANSCRIPT_SESSION_MISMATCH")
                check_metadata_fields(record["$set"])
            if record.get("type") == "gemini":
                _require(_validate_gemini_tokens_dict(record.get("tokens")),
                         "TRANSCRIPT_INGESTION_UNCONFIRMED")
                _require(_valid_sqlite_utf8_text(record.get("id"))
                         and _valid_sqlite_utf8_text(record.get("timestamp")),
                         "TRANSCRIPT_INGESTION_UNCONFIRMED")
                seen_ingestable_gemini = True
        _require(not first, "EMPTY_TRANSCRIPT")
        if project_hash not in allowed_hashes:
            if not framework_checked:
                framework_root = _registered_framework_root(root)
                framework_checked = True
            if framework_root is not None:
                allowed_hashes.update(_candidate_project_hashes(Path(framework_root)))
        _require(project_hash in allowed_hashes, "TRANSCRIPT_SESSION_MISMATCH")
        _require(seen_ingestable_gemini, "TRANSCRIPT_INGESTION_UNCONFIRMED")


class GeminiTranscriptProvider:
    """Owned observed Gemini CLI bytes; same strictness as the native/Claude providers."""

    def __init__(self, consumer_root, *, check=lambda: None):
        self.root = Path(consumer_root).resolve()
        self.check = check

    def validate(self, root, ref):
        self.check()
        _require(root == self.root, "TRANSCRIPT_ROOT_MISMATCH")
        _validate_gemini_ref(ref, ref["session_id"])
        _require(_decode(_read_native_metadata(r2._path(root, ref["ref_locator"]))) == ref, "REF_BYTES_MISMATCH")
        data = _read_native_metadata(r2._path(root, ref["manifest_locator"]))
        _require(_sha(data) == ref["manifest_sha256"], "MANIFEST_HASH_MISMATCH")
        m = _decode(data)
        _keys(m, {"schema_version", "provider", "provider_version", "binding", "snapshot",
                  "source", "native_payload", "captured_at", "platform", *AUTHORITY})
        _require(m["schema_version"] == "1.0" and m["provider"] == "owned-sessionend-snapshot"
                 and m["provider_version"] == "1.0"
                 and all(m[k] == v for k, v in AUTHORITY.items()), "INVALID_MANIFEST")
        _keys(m["binding"], _BINDING - {"transcript"})
        bound = {**m["binding"], "transcript": ref}
        _validate_request(dict(schema_version="1.3", binding=bound,
                               request_id=_sha(canonical_bytes(bound)),
                               publication=dict(first_published_at=m["captured_at"],
                                                publisher_version=GEMINI_PUBLISHER)), root)
        _require(m["binding"]["session_id"] == ref["session_id"]
                 and m["binding"]["consumer_root"] == str(root), "MANIFEST_BINDING_MISMATCH")
        _require(m["snapshot"] == {k: ref[k] for k in ("immutable_locator", "sha256", "size_bytes")},
                 "SNAPSHOT_BINDING_MISMATCH")
        _keys(m["source"], {"path", "before", "after"})
        _require(m["source"]["before"] == m["source"]["after"], "SNAPSHOT_UNSTABLE")
        _keys(m["source"]["before"], {"dev", "ino", "size", "mtime_ns", "ctime_ns"})
        _require(all(type(v) is int for v in m["source"]["before"].values())
                 and m["source"]["before"]["size"] == ref["size_bytes"], "INVALID_SOURCE_STAT")
        payload = m["native_payload"]
        _require(type(payload) is dict and payload.get("hook_event_name") == "SessionEnd"
                 and payload.get("session_id") == ref["session_id"]
                 and payload.get("reason") == m["binding"]["native_event"]["reason"]
                 and _same_root_dir(payload.get("cwd"), root)
                 and payload.get("transcript_path") == m["source"]["path"],
                 "INVALID_NATIVE_PAYLOAD")
        _require(datetime.fromisoformat(m["captured_at"]).tzinfo is not None, "INVALID_TIMESTAMP")
        _keys(m["platform"], {"os", "python", "gemini_version"})
        for value in m["platform"].values():
            _string(value)
        path = r2._path(root, ref["immutable_locator"])
        _require(path.stat().st_size == ref["size_bytes"], "TRANSCRIPT_BYTES_MISMATCH")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                self.check()
                digest.update(chunk)
        _require(digest.hexdigest() == ref["sha256"], "TRANSCRIPT_BYTES_MISMATCH")
        _validate_gemini_snapshot(path, ref["session_id"], root, self.check,
                                  observed_cwd=payload.get("cwd"))
        self.manifest = m
        self.check()
        return path


def _framework_identity(root):
    return framework_binding_identity(root, FRAMEWORK)


def _framework_preflight(root):
    """Structural rejection only; registration authority is established in-lease."""
    _require(not inherited_git_overrides(), "GIT_OVERRIDE")
    framework = FRAMEWORK.resolve(strict=True)
    if framework == root and _CLAUDE_PUBLICATION_ROOT.get() == root:
        _require((root / ".git").exists(), "FRAMEWORK_METADATA_MISSING")
        return
    _require(framework != root and framework.is_relative_to(root), "FRAMEWORK_ROOT_MISMATCH")
    _require(r2._path(root, framework.relative_to(root).as_posix()) == framework,
             "FRAMEWORK_ROOT_MISMATCH")
    for rel in (".gitmodules", "governance/framework.lock.json"):
        _require(r2._path(root, rel).is_file(), "FRAMEWORK_CONTROL_MISSING")
    _require((framework / ".git").exists(), "FRAMEWORK_METADATA_MISSING")


def _control_hashes(root):
    return tuple((rel, r2._digest(r2._path(root, rel)))
                 for rel in (".gitmodules", "governance/framework.lock.json"))


@dataclass(frozen=True, eq=False)
class _QualifiedFrameworkContext:
    lease: object
    root: Path
    framework: Path
    identity_bytes: bytes
    controls: tuple


# Transient scope membership, not a cache or a persistent authority source.
_QUALIFIED = {}


@contextmanager
def _qualified_framework(lease):
    root = r2._lease(lease)
    _framework_preflight(root)
    self_hosted = FRAMEWORK.resolve(strict=True) == root
    before = () if self_hosted else _control_hashes(root)
    identity = _framework_identity(root)  # The sole full native qualification.
    if self_hosted:
        # Reject pre-binding candidates before capturing an orphan transcript.
        owner = r2._owner(lease)
        _require(owner is not None and owner["state"] == "OWNED", "PREPARED_OWNER_REQUIRED")
        candidate = r2._json(r2._path(root, owner["candidate_identity"]["relative_path"]))
        _require("framework_binding" in candidate, "FRAMEWORK_BINDING_MISSING")
        _require("gate_policy_binding" in candidate, "GATE_POLICY_BINDING_MISSING")
    else:
        _require(_control_hashes(root) == before, "FRAMEWORK_CONTROL_DRIFT")
    framework = r2._path(root, identity["relative_path"])
    _require(framework == FRAMEWORK.resolve(strict=True), "FRAMEWORK_ROOT_MISMATCH")
    context = _QualifiedFrameworkContext(lease, root, framework, canonical_bytes(identity), before)
    _QUALIFIED[id(context)] = context
    try:
        yield context
    finally:
        _QUALIFIED.pop(id(context), None)


def _qualified_identity(lease, context):
    root = r2._lease(lease)
    _require(type(context) is _QualifiedFrameworkContext
             and _QUALIFIED.get(id(context)) is context
             and context.lease is lease and context.root == root, "INVALID_QUALIFIED_CONTEXT")
    return _decode(context.identity_bytes)  # Fresh value, immutable captured bytes.


def _check_framework_drift(lease, context, check=lambda: None):
    identity = _qualified_identity(lease, context)
    root = r2._lease(lease)
    check()
    _framework_preflight(root)
    _require(root.resolve(strict=True) == root and FRAMEWORK.resolve(strict=True) == context.framework,
             "FRAMEWORK_ROOT_DRIFT")
    if context.framework == root:
        _require(canonical_bytes(_framework_identity(root)) == context.identity_bytes,
                 "FRAMEWORK_CONTROL_DRIFT")
        check()
        return
    actual_top = Path(_git(context.framework, "rev-parse", "--show-toplevel")).resolve(strict=True)
    _require(actual_top == context.framework, "FRAMEWORK_WORKTREE_BINDING_DRIFT")
    check()
    relative = identity["relative_path"]
    expected = {relative: ("160000", identity["gitlink_oid"], "0"),
                ".gitmodules": ("100644", identity["registration_blob"], "0"),
                "governance/framework.lock.json": ("100644", identity["lock_blob"], "0")}
    raw = _git(root, "ls-files", "--stage", "-z", "--", *expected)
    actual = {}
    for entry in raw.rstrip("\0").split("\0"):
        header, sep, path = entry.partition("\t")
        _require(sep and path not in actual, "FRAMEWORK_INDEX_DRIFT")
        actual[path] = tuple(header.split())
    _require(actual == expected, "FRAMEWORK_INDEX_DRIFT")
    check()
    _require(_git(root, "rev-parse", "--verify", "HEAD:" + relative) == identity["gitlink_oid"],
             "FRAMEWORK_ADOPTION_DRIFT")
    check()
    status = _git(context.framework, "status", "--porcelain=v2", "--branch", "--untracked-files=all")
    lines = status.splitlines()
    heads = [line.removeprefix("# branch.oid ") for line in lines if line.startswith("# branch.oid ")]
    _require(heads == [identity["checkout_head"]] and all(line.startswith("# ") for line in lines),
             "FRAMEWORK_WORKTREE_DRIFT")
    _require(_control_hashes(root) == context.controls, "FRAMEWORK_CONTROL_DRIFT")
    check()


def _validate_request(request, root):
    _keys(request, {"schema_version", "request_id", "binding", "publication"})
    version = request["schema_version"]
    _require(version in _VERSIONS, "UNKNOWN_REQUEST_VERSION")
    publisher, event_provider = _VERSIONS[version]
    _hash(request["request_id"])
    b = request["binding"]
    _keys(b, _BINDING)
    _require(b["consumer_root"] == str(root), "CONSUMER_ROOT_MISMATCH")
    sid = b["session_id"]
    _require(type(sid) is str and bool(r2._ID.fullmatch(sid)), "INVALID_SESSION")
    _require(type(b["generation"]) is int and b["generation"] > 0, "INVALID_GENERATION")
    _hash(b["envelope_sha256"])
    _hash(b["text_digest"])
    r2._candidate(root, sid, b["candidate_identity"])
    f = b["framework"]
    if version == "1.2" and type(f) is dict and f.get("layout") == "self_hosted":
        _keys(f, {"layout", "relative_path", "checkout_head", "controls_sha256"})
        _require(f["relative_path"] == "." and type(f["checkout_head"]) is str
                 and bool(_OID.fullmatch(f["checkout_head"])), "INVALID_FRAMEWORK_IDENTITY")
        _hash(f["controls_sha256"])
    else:
        _keys(f, {"relative_path", "gitlink_oid", "checkout_head", "adopted_commit", "registration_blob", "lock_blob"})
        _relative(f["relative_path"])
        for key in set(f) - {"relative_path"}:
            _require(type(f[key]) is str and bool(_OID.fullmatch(f[key])), "INVALID_FRAMEWORK_IDENTITY")
        _require(f["gitlink_oid"] == f["checkout_head"] == f["adopted_commit"], "FRAMEWORK_MISMATCH")
    e = b["native_event"]
    _keys(e, {"provider", "event", "reason"})
    _require(e["provider"] == event_provider and e["event"] == "SessionEnd", "INVALID_EVENT")
    _string(e["reason"])
    {"1.0": _validate_ref, "1.1": _validate_native_ref,
     "1.2": _validate_claude_ref, "1.3": _validate_gemini_ref}[version](b["transcript"], sid)
    _keys(request["publication"], {"first_published_at", "publisher_version"})
    _require(request["publication"]["publisher_version"] == publisher, "INVALID_PUBLISHER")
    timestamp = datetime.fromisoformat(request["publication"]["first_published_at"])
    _require(timestamp.tzinfo is not None, "INVALID_TIMESTAMP")
    _require(_sha(canonical_bytes(b)) == request["request_id"], "REQUEST_ID_MISMATCH")
    return b


def _base(root, sid):
    return r2._closeout_request_slot(root, sid).parent.relative_to(root).as_posix()


def _check_owner(owner, binding):
    for key in ("consumer_root", "session_id", "generation", "candidate_identity", "text_digest"):
        _require(owner[key] == binding[key], "OWNER_REQUEST_MISMATCH: " + key)


def _live(lease, request, provider, *, qualified_context=None):
    root = r2._lease(lease)
    b = _validate_request(request, root)
    r2._identity(root, b["session_id"])
    envelope = r2._path(root, f'artifacts/runtime/sessions/{b["session_id"]}/session-envelope.json')
    _require(r2._digest(envelope) == b["envelope_sha256"], "ENVELOPE_DRIFT")
    # A matching digest proves the envelope did not change, not that it belongs
    # to this request's provider. Without this a request can ride an envelope
    # another provider's SessionStart issued, in either direction.
    allowed_envelope = _ENVELOPE_PROVIDERS.get(b["native_event"]["provider"])
    # An unmapped provider fails closed rather than skipping this leg. Today
    # _validate_request already pins the provider per request version, so this
    # is unreachable; it exists so that adding a version cannot silently bypass
    # the check. The development-time control is the mapping-coverage test.
    _require(allowed_envelope is not None, "ENVELOPE_PROVIDER_UNMAPPED")
    # The canonical reader, not a raw parse: it already binds provider to
    # repo_binding.source, so this adds the request-to-envelope leg only.
    declared = (r2.read_session_envelope(b["session_id"], root) or {}).get("provider")
    _require(declared in allowed_envelope, "ENVELOPE_PROVIDER_MISMATCH")
    if qualified_context is None:
        identity = _framework_identity(root)
    else:
        _require(request["schema_version"] in ("1.1", "1.2", "1.3"), "INVALID_QUALIFIED_CONTEXT")
        identity = _qualified_identity(lease, qualified_context)
    _require(identity == b["framework"], "FRAMEWORK_DRIFT")
    _require(type(provider) is provider_class_for(request["schema_version"]),
             "TRANSCRIPT_RETENTION_UNQUALIFIED")
    transcript = provider.validate(root, b["transcript"])
    if request["schema_version"] in ("1.1", "1.2", "1.3"):
        _require(provider.manifest["binding"] == {k: v for k, v in b.items() if k != "transcript"}, "MANIFEST_BINDING_MISMATCH")
    owner = r2._matching(lease, b["session_id"], b["generation"])
    _check_owner(owner, b)
    r2._payloads(lease, owner)
    cand = r2._json(r2._path(root, owner["candidate_identity"]["relative_path"]))
    binding_required = (identity.get("layout") == "self_hosted" or
                        (FRAMEWORK != root and FRAMEWORK.is_relative_to(root) and owner["state"] == "OWNED"))
    if "framework_binding" in cand:
        _require(cand["framework_binding"] == b["framework"], "FRAMEWORK_DRIFT")
    elif binding_required:
        _require(False, "FRAMEWORK_BINDING_MISSING")
    if "gate_policy_binding" in cand:
        _require(isinstance(cand["gate_policy_binding"], dict), "GATE_POLICY_BINDING_INVALID")
        _require(cand["gate_policy_binding"] == gate_policy_binding_identity(root), "GATE_POLICY_DRIFT")
    elif binding_required:
        _require(False, "GATE_POLICY_BINDING_MISSING")
    return owner, transcript


def publish_request(consumer_root: Path, session_id: str, transcript_ref: dict,
                    provider: FixtureTranscriptProvider, *, reason="fixture-normal-quit") -> dict:
    """Explicit fixture core API. Does not consume, start a worker or touch text."""
    with r2.execution_exclusion(consumer_root) as lease:
        return _publish_request_with_lease(lease, session_id, transcript_ref, provider, reason=reason)


def _publish_request_with_lease(lease, session_id, transcript_ref, provider, *,
                                reason="fixture-normal-quit", check=lambda: None, qualified_context=None):
    version = {FixtureTranscriptProvider: "1.0", NativeTranscriptProvider: "1.1",
               ClaudeTranscriptProvider: "1.2", GeminiTranscriptProvider: "1.3"}.get(type(provider))
    _require(version is not None, "TRANSCRIPT_RETENTION_UNQUALIFIED")
    publisher, event_provider = _VERSIONS[version]
    check()
    root = r2._lease(lease)
    if qualified_context is not None:
        _require(version in ("1.1", "1.2", "1.3"), "INVALID_QUALIFIED_CONTEXT")
        _qualified_identity(lease, qualified_context)
    slot = r2._closeout_request_slot(root, session_id)
    if slot.exists():
        existing = _read(slot)
        b = _validate_request(existing, root)
        _require(b["session_id"] == session_id and b["transcript"] == transcript_ref
                 and b["native_event"]["reason"] == reason, "REQUEST_CONFLICT")
        if _finalized_path(root, b).exists():
            return _finalize(lease, existing)
        _live(lease, existing, provider)
        return {"status": "ALREADY_REQUESTED", "request_id": existing["request_id"]}
    r2._identity(root, session_id)
    _require(not r2._completion(root, session_id), "CONSUMED_WITHOUT_REQUEST")
    o = r2._matching(lease, session_id)
    _require(o["state"] == "OWNED", "PREPARED_OWNER_REQUIRED")
    envelope = r2._path(root, f"artifacts/runtime/sessions/{session_id}/session-envelope.json")
    b = {k: o[k] for k in ("consumer_root", "session_id", "generation", "candidate_identity", "text_digest")}
    identity = (_framework_identity(root) if qualified_context is None
                else _qualified_identity(lease, qualified_context))
    b.update(envelope_sha256=r2._digest(envelope), framework=identity,
             transcript=transcript_ref,
             native_event={"provider": event_provider, "event": "SessionEnd", "reason": reason})
    request = {"schema_version": version, "request_id": _sha(canonical_bytes(b)), "binding": b,
               "publication": {"first_published_at": datetime.now(timezone.utc).isoformat(),
                               "publisher_version": publisher}}
    _live(lease, request, provider, qualified_context=qualified_context)
    if qualified_context is not None:
        _check_framework_drift(lease, qualified_context, check)
    check()
    _publish(lease, slot.relative_to(root).as_posix(), request)
    check()
    _validate_request(_read(slot), root)
    check()
    return {"status": "REQUESTED", "request_id": request["request_id"]}

def _attempts(root, request):
    b = request["binding"]
    directory = r2._path(root, _base(root, b["session_id"]) + "/attempts")
    values = []
    for path in sorted(directory.glob("*.json")):
        r2._path(root, path.relative_to(root).as_posix())
        a = _read(path)
        _keys(a, {"schema_version", "attempt_id", "request_id", "request_sha256", "generation",
                  "execution_origin", "state", "receipt_identity"})
        _require(a["schema_version"] == "1.0" and a["attempt_id"] == path.stem
                 and bool(re.fullmatch(r"[0-9a-f]{32}", path.stem))
                 and a["request_id"] == request["request_id"]
                 and a["request_sha256"] == _sha(canonical_bytes(request))
                 and type(a["generation"]) is int and a["generation"] == b["generation"]
                 and a["execution_origin"] == ORIGIN and a["state"] == "RUNNING", "ATTEMPT_MISMATCH")
        rid = a["receipt_identity"]
        _require(rid is None or (type(rid) is str and bool(r2._RECEIPT_ID.fullmatch(rid))), "ATTEMPT_MISMATCH")
        values.append((path, a))
    _require(sum(a["receipt_identity"] is not None for _, a in values) <= 1, "AMBIGUOUS_ATTEMPT")
    return values


def _claim(lease, request):
    b = request["binding"]
    a = dict(schema_version="1.0", attempt_id=f"{len(_attempts(lease.root, request)) + 1:032d}",
             request_id=request["request_id"], request_sha256=_sha(canonical_bytes(request)),
             generation=b["generation"], execution_origin=ORIGIN, state="RUNNING", receipt_identity=None)
    path = _base(lease.root, b["session_id"]) + "/attempts/" + a["attempt_id"] + ".json"
    _publish(lease, path, a)
    return path, a


def _begin_intent_path(root, request, attempt):
    return r2._path(root, _base(root, request["binding"]["session_id"])
                    + "/begin-intent/" + attempt["attempt_id"] + ".json")


def _begin_intent_record(request, attempt, receipt_identity):
    return {"schema_version": "1.0", "request_id": request["request_id"],
            "request_sha256": _sha(canonical_bytes(request)), "attempt_id": attempt["attempt_id"],
            "generation": request["binding"]["generation"], "receipt_identity": receipt_identity}


def _bind_attempt(lease, path, attempt, owner):
    _require(attempt["receipt_identity"] in (None, owner["receipt_identity"]), "RECEIPT_RESERVATION_CONFLICT")
    attempt = {**attempt, "receipt_identity": owner["receipt_identity"]}
    _publish(lease, path, attempt, replace=True)
    return attempt


def _release_path(root, b):
    return r2._path(root, f'{r2.AREA}/releases/{b["generation"]}.json')


def _finalized_path(root, b):
    return r2._path(root, _base(root, b["session_id"]) + "/finalized.json")


def _ingestion_record(request, attempt):
    return {"schema_version": "1.0", "request_id": request["request_id"],
            "request_sha256": _sha(canonical_bytes(request)),
            "attempt_id": attempt["attempt_id"], "receipt_identity": attempt["receipt_identity"],
            "transcript": request["binding"]["transcript"], "state": "VERIFIED"}


def _ingestion_path(root, request, attempt):
    return r2._path(root, _base(root, request["binding"]["session_id"])
                    + "/ingestion/" + attempt["attempt_id"] + ".json")


def _ingestion_proof(root, request, attempt):
    path = _ingestion_path(root, request, attempt)
    _require(path.is_file() and canonical_bytes(_read(path)) == canonical_bytes(_ingestion_record(request, attempt)),
             "TRANSCRIPT_INGESTION_UNCONFIRMED")
    return path



def _receipt_material_path(root, request, attempt):
    return r2._path(root, _base(root, request["binding"]["session_id"])
                    + "/receipt-material/" + attempt["attempt_id"] + ".json")


def _daily_claim_proof(root, receipt):
    """Bind the relevant record bytes, not the appendable daily file."""
    from governance_tools.memory_record import (
        _iter_session_derived_records, build_record_identity, MEMORY_TYPE_SESSION_DERIVED)
    if (not receipt["memory_write_claim_verified"]
            or receipt["daily_memory_write_status"] not in {"written", "already_present"}):
        return None  # Preserve negative/skipped historical claims; never upgrade them.
    path = Path(receipt["daily_memory_path"])
    _require(path.is_absolute(), "DAILY_CLAIM_PATH")
    try:
        relative = path.relative_to(root).as_posix()
    except ValueError as exc:
        raise HandoffError("DAILY_CLAIM_PATH") from exc
    path = r2._path(root, relative)
    _require(path.is_relative_to(root / "memory"), "DAILY_CLAIM_PATH")
    # Canonical writer emits a top-level memory_type line followed by indented
    # fields. Preserve those exact bytes, including unknown/duplicate fields.
    blocks = []
    current = None
    for line in path.read_bytes().splitlines(keepends=True):
        if line.startswith(b"- memory_type:"):
            if current is not None:
                blocks.append(b"".join(current))
            current = [line]
        elif current is not None and line.startswith(b"  "):
            current.append(line)
        elif current is not None:
            blocks.append(b"".join(current))
            current = None
    if current is not None:
        blocks.append(b"".join(current))
    matches = []
    for block in blocks:
        records = _iter_session_derived_records(block.decode("utf-8"))
        if (len(records) == 1 and records[0].get("memory_type") == MEMORY_TYPE_SESSION_DERIVED
                and build_record_identity(records[0]) == receipt["daily_memory_record_identity"]):
            matches.append(block)
    _require(len(matches) == 1, "DAILY_CLAIM_MISSING_OR_AMBIGUOUS")
    return {"relative_path": relative, "record_identity": receipt["daily_memory_record_identity"],
            "record_sha256": _sha(matches[0])}


def _receipt_material_record(lease, request, attempt, receipt):
    """Validate and bind a fully built receipt; never rebuild its observations."""
    root = r2._lease(lease)
    b = request["binding"]
    owner = r2._matching(lease, b["session_id"], b["generation"])
    _check_owner(owner, b)
    _require(owner["state"] == "HOLD"
             and owner["hold_reason"] in {"closeout_pending", "failed", r2._CANONICAL_CLOSEOUT_MISMATCH},
             "RECEIPT_MATERIAL_OWNER")
    r2._receipt_schema(receipt)
    _require(receipt.get("r2_binding") == r2.receipt_binding(owner)
             and receipt["session_id"] == b["session_id"]
             and receipt["trigger_mode"] == "wrapper" and receipt["entrypoint"] == ENTRYPOINT
             and receipt["exit_code"] == 0
             and receipt["checksum_of_cleaned_path"] == b["text_digest"]
             and receipt["closeout_artifact_path"] == str(root / r2.TEXT)
             and attempt["receipt_identity"] == owner["receipt_identity"], "RECEIPT_MATERIAL_BINDING")
    _require(r2._completion(root, b["session_id"]), "RECEIPT_MATERIAL_COMPLETION")
    completion = r2._path(root, "artifacts/runtime/closeout-completions/" + b["session_id"] + ".json")
    required = json.loads(completion.read_bytes())["required_artifacts"]
    proofs = {relative: _sha(r2._path(root, relative).read_bytes()) for relative in required}
    proofs[completion.relative_to(root).as_posix()] = _sha(completion.read_bytes())
    ingestion = _ingestion_proof(root, request, attempt)
    attempt_path = r2._path(root, _base(root, b["session_id"]) + "/attempts/" + attempt["attempt_id"] + ".json")
    exact = r2._bytes(receipt)
    return {"schema_version": "1.0", "consumer_root": str(root), "session_id": b["session_id"],
            "generation": b["generation"], "request_id": request["request_id"],
            "request_sha256": _sha(canonical_bytes(request)), "attempt_id": attempt["attempt_id"],
            "attempt_sha256": _sha(attempt_path.read_bytes()), "receipt_identity": owner["receipt_identity"],
            "receipt_relative_path": r2._receipt_relative(owner),
            "ingestion_relative_path": ingestion.relative_to(root).as_posix(),
            "ingestion_sha256": _sha(ingestion.read_bytes()), "candidate_identity": b["candidate_identity"],
            "text_digest": b["text_digest"], "receipt": receipt, "receipt_sha256": _sha(exact),
            "artifact_proofs": proofs, "daily_claim_proof": _daily_claim_proof(root, receipt)}


def _checkpoint_receipt_material(lease, request, receipt):
    linked = [(p, a) for p, a in _attempts(lease.root, request) if a["receipt_identity"] is not None]
    _require(len(linked) == 1, "MISSING_RESERVED_ATTEMPT")
    attempt = linked[0][1]
    material = _receipt_material_record(lease, request, attempt, receipt)
    path = _receipt_material_path(lease.root, request, attempt)
    _publish(lease, path.relative_to(lease.root).as_posix(), material)
    _require(_read(path) == material, "RECEIPT_MATERIAL_READBACK")


def _validate_receipt_material(lease, request, attempt, receipt_path):
    path = _receipt_material_path(lease.root, request, attempt)
    _require(path.is_file(), "FAILED_HOLD: no receipt; core replay forbidden")
    material = _read(path)
    _require(type(material) is dict and type(material.get("receipt")) is dict, "RECEIPT_MATERIAL_INVALID")
    expected = _receipt_material_record(lease, request, attempt, material["receipt"])
    _require(canonical_bytes(material) == canonical_bytes(expected), "RECEIPT_MATERIAL_MISMATCH")
    exact = r2._bytes(material["receipt"])
    if receipt_path.exists():
        _require(receipt_path.read_bytes() == exact, "RECEIPT_MATERIAL_CONFLICT")
    return material["receipt"]


def _recover_receipt_material(lease, request, attempt, receipt_path):
    receipt = _validate_receipt_material(lease, request, attempt, receipt_path)
    if not receipt_path.exists():
        r2.publish_receipt(lease, receipt)
    _require(receipt_path.read_bytes() == r2._bytes(receipt), "RECEIPT_MATERIAL_READBACK")


def _validate_final_receipt(root, b, attempt, receipt_bytes):
    expected = {"schema_version": "1.0", "consumer_root": str(root), "session_id": b["session_id"],
                "generation": b["generation"], "candidate_identity": b["candidate_identity"],
                "expected_text_digest": b["text_digest"], "receipt_identity": attempt["receipt_identity"]}
    receipt = json.loads(receipt_bytes)
    r2._receipt_schema(receipt)
    _require(receipt_bytes == r2._bytes(receipt), "NONCANONICAL_RECEIPT")
    _require(receipt.get("r2_binding") == expected and receipt.get("exit_code") == 0
             and receipt.get("schema_version") == "1.5" and receipt.get("session_id") == b["session_id"]
             and receipt.get("trigger_mode") == "wrapper" and receipt.get("entrypoint") == ENTRYPOINT
             and receipt.get("checksum_of_cleaned_path") == b["text_digest"]
             and receipt.get("closeout_artifact_path") == str(root / r2.TEXT), "RECEIPT_PROOF_MISMATCH")
    return expected


def _finalization_record(root, request):
    """Rebuild deterministic finalization from immutable A proofs only."""
    b = _validate_request(request, root)
    attempts = [(p, a) for p, a in _attempts(root, request) if a["receipt_identity"] is not None]
    _require(len(attempts) == 1, "MISSING_RESERVED_ATTEMPT")
    attempt_path, attempt = attempts[0]
    ingestion_path = _ingestion_proof(root, request, attempt)
    receipt_path = r2._path(root, f'artifacts/runtime/closeout-receipts/closeout_receipt_{attempt["receipt_identity"]}.json')
    receipt_bytes = receipt_path.read_bytes()
    expected = _validate_final_receipt(root, b, attempt, receipt_bytes)
    release_path = _release_path(root, b)
    release_bytes = release_path.read_bytes()
    _require(release_bytes == r2._bytes({**expected, "receipt_sha256": _sha(receipt_bytes), "state": "RELEASED"}),
             "RELEASE_PROOF_MISMATCH")
    return {"schema_version": "1.0", "request_id": request["request_id"],
             "request_sha256": _sha(canonical_bytes(request)), "execution_origin": ORIGIN,
             "attempt_id": attempt["attempt_id"], "attempt_sha256": _sha(attempt_path.read_bytes()),
             "receipt_identity": attempt["receipt_identity"], "receipt_sha256": _sha(receipt_bytes),
             "release_sha256": _sha(release_bytes),
             "ingestion_sha256": _sha(ingestion_path.read_bytes()), "state": "FINALIZED"}


def validate_finalization(lease, session_id, *, expected_owner=None):
    """Read-only readiness gate shared by R2 next-acquire and handoff retries.

    Never reads current owner/shared text. R2 supplies its already-validated
    previous owner when deciding whether that exact generation may be replaced.
    """
    root = r2._lease(lease)
    request = _read(r2._closeout_request_slot(root, session_id))
    binding = _validate_request(request, root)
    _require(binding["session_id"] == session_id, "REQUEST_SESSION_MISMATCH")
    if expected_owner is not None:
        _check_owner(expected_owner, binding)
    expected = _finalization_record(root, request)
    if expected_owner is not None:
        _require(expected_owner["state"] == "RELEASED"
                 and expected_owner["receipt_identity"] == expected["receipt_identity"]
                 and expected_owner["receipt_sha256"] == expected["receipt_sha256"],
                 "OWNER_FINALIZATION_MISMATCH")
    actual = _read(_finalized_path(root, binding))
    _require(canonical_bytes(actual) == canonical_bytes(expected), "FINALIZATION_PROOF_MISMATCH")
    return expected


def _finalize(lease, request):
    root = r2._lease(lease)
    b = _validate_request(request, root)
    final_path = _finalized_path(root, b)
    exists = final_path.exists()
    if exists:
        # Once B may have advanced, only immutable A evidence is admissible.
        validate_finalization(lease, b["session_id"])
    else:
        # A cannot lose ownership before this publication: next-acquire checks
        # this exact proof under the same lease. A release record alone is NOT
        # evidence that the mutable owner transition completed.
        owner = r2._matching(lease, b["session_id"], b["generation"])
        _check_owner(owner, b)
        _require(owner["state"] == "RELEASED", "OWNER_NOT_RELEASED")
        r2._verify_release(lease, owner)
        final = _finalization_record(root, request)
        _require(owner["receipt_identity"] == final["receipt_identity"]
                 and owner["receipt_sha256"] == final["receipt_sha256"],
                 "OWNER_FINALIZATION_MISMATCH")
        _publish(lease, final_path.relative_to(root).as_posix(), final)
        validate_finalization(lease, b["session_id"], expected_owner=owner)
    return {"status": "ALREADY_FINALIZED" if exists else "FINALIZED", "request_id": request["request_id"],
            "execution_origin": ORIGIN, "fixture_only": request["schema_version"] == "1.0"}


def _can_resume_from_begin(root, request, owner, attempts):
    """Check for this handoff's reservation before its first core invocation."""
    b = request["binding"]
    if (owner["state"] != "HOLD" or owner["hold_reason"] != "closeout_pending"
            or owner["receipt_identity"] is None or owner["session_id"] != b["session_id"]
            or owner["generation"] != b["generation"] or not attempts
            or any(a["receipt_identity"] is not None for _, a in attempts)):
        return False
    attempt = attempts[-1][1]
    try:
        # Other entries mint their own identity. An exact match ties this
        # reservation to our begin, and the unbound claim means after_begin
        # never finished the mandatory binding that precedes the core.
        intent = _begin_intent_path(root, request, attempt)
        expected = _begin_intent_record(request, attempt, owner["receipt_identity"])
        if not intent.is_file() or intent.read_bytes() != canonical_bytes(expected):
            return False
        if (r2._path(root, r2._receipt_relative(owner)).exists()
                or _receipt_material_path(root, request, attempt).exists()
                or _ingestion_path(root, request, attempt).exists()
                or _release_path(root, b).exists() or _finalized_path(root, b).exists()
                or r2._completion(root, b["session_id"])):
            return False
        db = r2._path(root, "artifacts/codeburn_closeout_ingest.db")
        try:
            db.stat()
        except FileNotFoundError:
            return True
        transcript = r2._path(root, b["transcript"]["immutable_locator"])
        return _ingestion_count(db, b["session_id"], transcript, b["native_event"]["provider"]) == 0
    except (OSError, r2.OwnershipError, sqlite3.Error):
        # An unreadable marker or database cannot establish absence.
        return False


def _validate_recovery_owner(lease, request, owner):
    """Read-only proof chain shared by status and recovery; never binds attempts."""
    root, b = r2._lease(lease), request["binding"]
    if owner["state"] == "RELEASED":
        r2._verify_release(lease, owner)
        final = _finalization_record(root, request)
        _require(owner["receipt_identity"] == final["receipt_identity"]
                 and owner["receipt_sha256"] == final["receipt_sha256"], "OWNER_FINALIZATION_MISMATCH")
        return {"status": "RECOVERABLE", "recovery_kind": "finalization"}
    if owner["state"] != "HOLD":
        return {"status": "UNKNOWN", "reason": "NO_RECOVERY_PENDING"}
    if owner["hold_reason"] not in {"closeout_pending", "failed", r2._CANONICAL_CLOSEOUT_MISMATCH}:
        return {"status": "UNKNOWN", "reason": "PREPARATION_HOLD"}
    attempts = _attempts(root, request)
    linked = [(p, a) for p, a in attempts if a["receipt_identity"] is not None]
    receipt_path = r2._path(root, r2._receipt_relative(owner))
    if not linked:
        _require(not receipt_path.exists(), "MISSING_RESERVED_ATTEMPT")
        if _can_resume_from_begin(root, request, owner, attempts):
            return {"status": "RECOVERABLE", "recovery_kind": "resume_from_begin"}
        return {"status": "EARLY_HOLD_UNKNOWN", "reason": "NO_BOUND_ATTEMPT"}
    _require(len(linked) == 1 and linked[0][1]["receipt_identity"] == owner["receipt_identity"],
             "RECEIPT_RESERVATION_CONFLICT")
    attempt = linked[0][1]
    material = _receipt_material_path(root, request, attempt)
    if not receipt_path.exists() and not material.exists():
        return {"status": "EARLY_HOLD_UNKNOWN", "reason": "NO_RECEIPT_OR_CHECKPOINT"}
    _ingestion_proof(root, request, attempt)
    if material.exists():
        receipt = _validate_receipt_material(lease, request, attempt, receipt_path)
        receipt_bytes = r2._bytes(receipt)
    else:
        receipt_bytes = receipt_path.read_bytes()
    expected = _validate_final_receipt(root, b, attempt, receipt_bytes)
    sha = _sha(receipt_bytes)
    _require(owner["receipt_sha256"] in (None, sha), "RELEASE_PROOF_INVALID")
    if receipt_path.exists():
        r2._receipt_proof(lease, owner)
    else:
        _require(owner["hold_reason"] in {"closeout_pending", r2._CANONICAL_CLOSEOUT_MISMATCH},
                 "RELEASE_PROOF_INVALID")
        _require(r2._completion(root, b["session_id"], verify_canonical=True), "RELEASE_PROOF_INVALID")
    release = _release_path(root, b)
    if release.exists():
        _require(release.read_bytes() == r2._bytes({**expected, "receipt_sha256": sha, "state": "RELEASED"}),
                 "RELEASE_PROOF_MISMATCH")
    return {"status": "RECOVERABLE", "recovery_kind": "release" if receipt_path.exists() else "tail_receipt"}


def validate_recovery_readiness(lease, request, provider):
    """Inspect existing proofs only. PASS is not execution authorization."""
    root = r2._lease(lease)
    b = _validate_request(request, root)
    if _finalized_path(root, b).exists():
        validate_finalization(lease, b["session_id"])
        return {"status": "FINALIZED"}
    owner, _ = _live(lease, request, provider)
    return _validate_recovery_owner(lease, request, owner)


def _ingestion_count(db, sid, transcript, provider_name):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute("SELECT COUNT(*) FROM step_ingestion_provenance p JOIN steps s ON p.step_id=s.step_id "
                            "WHERE s.session_id=? AND p.provider=? AND p.source_artifact_path=?",
                            (sid, provider_name, str(transcript))).fetchone()[0]


def _verify_ingestion(root, sid, transcript, provider_name):
    """Verify actual persisted ingestor rows, not the fail-silent bridge return.

    The provider is taken from the request's own event binding, so a request
    can only be satisfied by rows its own ingestor wrote. It is never widened
    to "any provider": codex rows cannot finalize a claude request.
    """
    _require(provider_name in {p for _, p in _VERSIONS.values()}, "TRANSCRIPT_INGESTION_UNCONFIRMED")
    db = r2._path(root, "artifacts/codeburn_closeout_ingest.db")
    _require(db.is_file(), "TRANSCRIPT_INGESTION_UNCONFIRMED")
    _require(_ingestion_count(db, sid, transcript, provider_name) > 0, "TRANSCRIPT_INGESTION_UNCONFIRMED")


def consume_exact_request(consumer_root: Path, request_id: str, *, session_id: str,
                          provider: FixtureTranscriptProvider) -> dict:
    """Consume one explicitly addressed slot and hash; never select latest request."""
    _hash(request_id)
    with r2.execution_exclusion(consumer_root) as lease:
        root = r2._lease(lease)
        slot = r2._closeout_request_slot(root, session_id)
        request = _read(slot)
        b = _validate_request(request, root)
        _require(request["request_id"] == request_id and b["session_id"] == session_id, "REQUEST_ID_MISMATCH")
        # Only a complete finalization permits immutable-only late retry.
        if _finalized_path(root, b).exists():
            return _finalize(lease, request)
        owner, transcript = _live(lease, request, provider)
        if owner["state"] == "RELEASED":
            _validate_recovery_owner(lease, request, owner)
            return _finalize(lease, request)
        attempts = _attempts(root, request)
        reserved = [(p, a) for p, a in attempts if a["receipt_identity"] is not None]
        if owner["state"] == "HOLD":
            _require(owner["hold_reason"] in {"closeout_pending", "failed", r2._CANONICAL_CLOSEOUT_MISMATCH}
                     and owner["receipt_identity"] is not None, "FAILED_HOLD")
            if reserved:
                _require(reserved[0][1]["receipt_identity"] == owner["receipt_identity"], "RECEIPT_RESERVATION_CONFLICT")
                linked = [a for _, a in _attempts(root, request) if a["receipt_identity"] is not None]
                _require(len(linked) == 1, "MISSING_RESERVED_ATTEMPT")
                attempt = linked[0]
                _ingestion_proof(root, request, attempt)
                readiness = _validate_recovery_owner(lease, request, owner)
                _require(readiness["status"] == "RECOVERABLE", "FAILED_HOLD: no receipt; core replay forbidden")
                receipt = r2._path(root, r2._receipt_relative(owner))
                material_path = _receipt_material_path(root, request, attempt)
                if not receipt.is_file() or material_path.exists():
                    _recover_receipt_material(lease, request, attempt, receipt)
                r2.finalize_release(lease, receipt)
                return _finalize(lease, request)
            _require(owner["hold_reason"] != r2._CANONICAL_CLOSEOUT_MISMATCH, "MISSING_RESERVED_ATTEMPT")
            _require(bool(attempts), "MISSING_CLAIM")
            # Only the last claim could have reached begin. Bind it in after_begin,
            # never during inspection or before rechecking the reservation.
            claim_path, attempt = attempts[-1]
            if not _can_resume_from_begin(root, request, owner, attempts):
                proof = _ingestion_path(root, request, attempt)
                if proof.is_file():
                    _read(proof)  # Preserve malformed proof errors without binding the claim.
                raise HandoffError("TRANSCRIPT_INGESTION_UNCONFIRMED")
            path = claim_path.relative_to(root).as_posix()
            begin_options = dict(generation=b["generation"], resume_receipt_identity=owner["receipt_identity"])
        else:
            _require(owner["state"] == "OWNED" and not reserved
                     and not r2._completion(root, session_id), "FAILED_HOLD: cannot replay")
            path, attempt = _claim(lease, request)
            identity = r2.mint_receipt_identity()
            intent = _begin_intent_path(root, request, attempt)
            _publish(lease, intent.relative_to(root).as_posix(), _begin_intent_record(request, attempt, identity))
            begin_options = dict(begin_receipt_identity=identity)
        r2.bind_verified_handoff(
            lease, session_id=session_id,
            provider=request["binding"]["native_event"]["provider"],
            request_id=request["request_id"], attempt_relpath=path,
        )
        def verify_before_receipt(result):
            _require(result.get("session_id") == session_id, "RESULT_SESSION_MISMATCH")
            _verify_ingestion(root, session_id, transcript,
                              request["binding"]["native_event"]["provider"])
            linked = _read(r2._path(root, path))
            _publish(lease, _base(root, session_id) + "/ingestion/" + linked["attempt_id"] + ".json",
                     _ingestion_record(request, linked))

        from governance_tools.session_closeout_entry import _run_protected_closeout_with_lease
        result = _run_protected_closeout_with_lease(
            lease, session_id=session_id, transcript_path=transcript,
            # Evidence must name the agent that actually closed out; a codex
            # literal recorded a Claude closeout as Codex.
            agent_id=request["binding"]["native_event"]["provider"],
            trigger_mode="wrapper", entrypoint=ENTRYPOINT, ledger_write_allowed=False,
            after_begin=lambda o: _bind_attempt(lease, path, attempt, o),
            after_run=verify_before_receipt,
            before_receipt_material=lambda receipt: _checkpoint_receipt_material(lease, request, receipt),
            **begin_options)
        final = _finalize(lease, request)
        return {**final, "transcript_ingestion": "VERIFIED", "closeout_result": result}
