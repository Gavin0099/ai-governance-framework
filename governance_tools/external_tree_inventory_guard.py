#!/usr/bin/env python3
"""Detect bulk Git-tree inventories that identify an external repository.

Path-based CI scans and pre-push Git-object scans share the same identity,
decoding, and classification semantics.  The pre-push mode scans the
newly-reachable object closure described by updated-ref pairs; it does not
claim byte-for-byte equivalence with Git's wire pack.

Exit codes used by the CLI:
  0 — no externally identified bulk tree inventory was found
  1 — an externally identified bulk tree inventory was found
  2 — a JSON input could not be decoded or parsed
  3 — a bulk tree inventory lacks reliable repository identity
"""

from __future__ import annotations

import argparse
import codecs
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any, BinaryIO, Iterable, Iterator, Sequence, TextIO
from urllib.parse import urlparse


STATUS_PASS = "PASS"
STATUS_BLOCKED = "BLOCKED"
STATUS_UNREADABLE = "UNREADABLE"
STATUS_ACKNOWLEDGED_UNREADABLE = "ACKNOWLEDGED_UNREADABLE"
HISTORICAL_DEBT_SCHEMA = "external-tree-historical-json-debt.v1"
HISTORICAL_DEBT_FILENAME = "external-tree-json-debt.json"
STATUS_UNATTRIBUTED_BULK_INVENTORY = "UNATTRIBUTED_BULK_INVENTORY"
DEFAULT_ENTRY_THRESHOLD = 100
IDENTITY_CONFIG_SCHEMA = "external-tree-inventory-guard-identities.v1"
IDENTITY_CONFIG_REL = Path("governance/external-tree-inventory-guard.json")
REPOSITORY_ROOT_TOKEN = "@repository-root"
SCANNER_ERROR_EXIT = 4
_OID_PATTERN = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_COMMENT_OID_PATTERN = re.compile(r"(?<![0-9a-fA-F])(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{40})(?![0-9a-fA-F])")
_COMMENT_UNICODE_PATTERN = re.compile(r"\\u([0-9a-fA-F]{4})")

_PATH_KEYS = ("path", "repo_path", "relative_path")
_OID_KEYS = ("oid", "blob_oid", "git_oid")
_REPOSITORY_ID_KEYS = {
    "repository",
    "repository_id",
    "repository_name",
    "repo",
    "repo_id",
    "repo_name",
    "source_repository",
    "consumer_repository",
}


@dataclass(frozen=True)
class CollectionEntryCount:
    json_path: str
    distinct_entry_count: int


@dataclass(frozen=True)
class CollectionFinding:
    json_path: str
    distinct_entry_count: int
    source_repository_identities: tuple[str, ...]
    status: str
    reason: str
    collection_entry_counts: tuple[CollectionEntryCount, ...]


@dataclass(frozen=True)
class _CollectionObservation:
    json_path: str
    entries: frozenset[tuple[str, str]]
    source_repository_identities: tuple[str, ...]


@dataclass(frozen=True)
class GuardResult:
    status: str
    threshold: int
    findings: tuple[CollectionFinding, ...]
    reason: str


@dataclass(frozen=True)
class PrePushUpdate:
    local_ref: str
    local_oid: str
    remote_ref: str
    remote_oid: str


@dataclass(frozen=True)
class BlobAssessment:
    oid: str
    path: str
    result: GuardResult


@dataclass(frozen=True)
class PrePushScanResult:
    update_count: int
    json_blob_count: int
    assessments: tuple[BlobAssessment, ...]


@dataclass(frozen=True)
class HistoricalJsonDebt:
    baseline_commit: str
    review_reference: str
    blobs: tuple[tuple[str, str], ...]


class IdentityConfigError(ValueError):
    """The shared repository identity configuration is unusable."""


class PrePushScanError(RuntimeError):
    """The updated-ref object closure could not be scanned safely."""


def _normalize_repository_identity(value: str) -> str:
    """Normalize an explicitly supplied identity without guessing aliases."""

    text = value.strip().replace("\\", "/")
    if not text:
        return ""

    scp_like = re.fullmatch(r"[^@/\\s]+@[^:/\\s]+:(?P<path>.+)", text)
    if scp_like is not None:
        text = scp_like.group("path")

    parsed = urlparse(text)
    if parsed.scheme and parsed.netloc:
        text = parsed.path

    text = text.split("?", 1)[0].split("#", 1)[0].strip("/")
    if text.lower().endswith(".git"):
        text = text[:-4]
    return text.casefold()


def _jsonc_text(text: str) -> str | None:
    """Mask comments and single trailing commas in one linear lexical scan.

    Comment OIDs include literal Unicode escapes, but other encodings such as
    base64 remain out of scope, as they do in strict JSON strings.
    """

    output = list(text)
    index = 0
    previous = ""
    comma = -1
    while index < len(text):
        char = text[index]
        if char in " \t\r\n":
            index += 1
            continue
        if text.startswith(("//", "/*"), index):
            start = index
            if text[index + 1] == "/":
                index += 2
                while index < len(text) and text[index] not in "\r\n":
                    index += 1
            else:
                end = text.find("*/", index + 2)
                if end == -1:
                    return None
                index = end + 2
            decoded_comment = _COMMENT_UNICODE_PATTERN.sub(
                lambda match: chr(int(match[1], 16)), text[start:index])
            if (_COMMENT_OID_PATTERN.search(text, start, index)
                    or _COMMENT_OID_PATTERN.search(decoded_comment)):
                raise ValueError("jsonc_comment_contains_object_id")
            for position in range(start, index):
                if text[position] not in "\r\n":
                    output[position] = " "
            continue
        if char in "}]" and comma >= 0:
            output[comma] = " "
        comma = index if char == "," and previous and previous not in "[{,:" else -1
        previous = char
        index += 1
        if char == '"':
            while index < len(text):
                if text[index] == "\\":
                    index += 2
                elif text[index] == '"':
                    index += 1
                    break
                else:
                    index += 1
            else:
                return None
    return "".join(output)


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document = dict(pairs)
    if len(document) != len(pairs):
        raise ValueError("json_unreadable:DuplicateKey")
    return document


def _unique_jsonc_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for key, value in pairs:
        if key in document:
            raise json.JSONDecodeError("duplicate_jsonc_key", "", 0)
        document[key] = value
    return document


def decode_json_bytes(raw: bytes, *, allow_jsonc: bool = True) -> Any:
    """Decode supported JSON byte encodings without working-tree mediation."""

    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise ValueError("json_unreadable:UnsupportedEncoding:utf-32")
    if raw.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        encoding = "utf-8"

    try:
        text = raw.decode(encoding)
    except UnicodeError as exc:
        raise ValueError(f"json_unreadable:{type(exc).__name__}") from exc
    try:
        return json.loads(text, object_pairs_hook=_unique_json_object)
    except json.JSONDecodeError as exc:
        if allow_jsonc:
            normalized = _jsonc_text(text)
            if normalized is not None:
                try:
                    return json.loads(normalized, object_pairs_hook=_unique_jsonc_object)
                except (ValueError, RecursionError):
                    pass
        raise ValueError(f"json_unreadable:{type(exc).__name__}") from exc


def load_repository_identity_values(config_path: Path) -> tuple[str, ...]:
    """Load and validate the literal identities without resolving repo-local tokens."""

    try:
        document = decode_json_bytes(config_path.read_bytes(), allow_jsonc=False)
    except OSError as exc:
        raise IdentityConfigError(
            f"repository identity config is unreadable: {config_path}: {type(exc).__name__}"
        ) from exc
    except ValueError as exc:
        raise IdentityConfigError(
            f"repository identity config is invalid: {config_path}: {exc}"
        ) from exc

    if not isinstance(document, dict) or document.get("schema") != IDENTITY_CONFIG_SCHEMA:
        raise IdentityConfigError(
            f"repository identity config schema must be {IDENTITY_CONFIG_SCHEMA}: {config_path}"
        )
    configured = document.get("repository_identities")
    if not isinstance(configured, list) or not configured:
        raise IdentityConfigError(
            f"repository identity config has no identities: {config_path}"
        )

    identities: list[str] = []
    for value in configured:
        if not isinstance(value, str) or not value.strip():
            raise IdentityConfigError(
                f"repository identity config contains a non-string or empty identity: {config_path}"
            )
        if not _normalize_repository_identity(value):
            raise IdentityConfigError(
                f"repository identity config contains an unusable identity: {config_path}"
            )
        identities.append(value.strip())
    return tuple(identities)


def load_repository_identities(config_path: Path, *, repository_root: Path) -> tuple[str, ...]:
    """Load the one shared identity authority used by CI and pre-push."""

    configured = load_repository_identity_values(config_path)
    return tuple(
        str(repository_root.resolve()) if value == REPOSITORY_ROOT_TOKEN else value
        for value in configured
    )


def _repository_identities(value: Any) -> set[str]:
    """Extract explicit repository identities from a declared identity value."""

    if isinstance(value, str):
        normalized = _normalize_repository_identity(value)
        return {normalized} if normalized else set()

    if not isinstance(value, dict):
        return set()

    identities: set[str] = set()
    for key in ("full_name", "slug", "url", "html_url", "path", "root"):
        candidate = value.get(key)
        if isinstance(candidate, str):
            normalized = _normalize_repository_identity(candidate)
            if normalized:
                identities.add(normalized)

    owner = value.get("owner")
    name = value.get("name")
    if isinstance(owner, str) and isinstance(name, str):
        normalized = _normalize_repository_identity(f"{owner}/{name}")
        if normalized:
            identities.add(normalized)
    elif isinstance(name, str):
        normalized = _normalize_repository_identity(name)
        if normalized:
            identities.add(normalized)

    return identities


def _direct_repository_identities(node: dict[str, Any]) -> set[str]:
    identities: set[str] = set()
    for key, value in node.items():
        if key.casefold() in _REPOSITORY_ID_KEYS:
            identities.update(_repository_identities(value))
    return identities


def _string_field(item: dict[str, Any], keys: Iterable[str]) -> str | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _bulk_entries(node: list[Any]) -> frozenset[tuple[str, str]]:
    distinct_entries: set[tuple[str, str]] = set()
    for item in node:
        if not isinstance(item, dict):
            continue
        path = _string_field(item, _PATH_KEYS)
        oid = _string_field(item, _OID_KEYS)
        if path is not None and oid is not None:
            distinct_entries.add((path, oid))
    return frozenset(distinct_entries)


def _json_path(parent: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{parent}[{key}]"
    return f"{parent}.{key}" if parent != "$" else f"$.{key}"


def _collect_observations(
    node: Any,
    *,
    inherited_identities: set[str],
    path: str,
) -> list[_CollectionObservation]:
    observations: list[_CollectionObservation] = []

    if isinstance(node, dict):
        current_identities = inherited_identities | _direct_repository_identities(node)
        for key, value in node.items():
            observations.extend(
                _collect_observations(
                    value,
                    inherited_identities=current_identities,
                    path=_json_path(path, key),
                )
            )
        return observations

    if not isinstance(node, list):
        return observations

    entries = _bulk_entries(node)
    if entries:
        observations.append(
            _CollectionObservation(
                json_path=path,
                entries=entries,
                source_repository_identities=tuple(sorted(inherited_identities)),
            )
        )

    for index, value in enumerate(node):
        observations.extend(
            _collect_observations(
                value,
                inherited_identities=inherited_identities,
                path=_json_path(path, index),
            )
        )
    return observations


def _aggregate_findings(
    observations: Sequence[_CollectionObservation],
    *,
    expected_identities: set[str],
    threshold: int,
) -> tuple[CollectionFinding, ...]:
    grouped: dict[tuple[str, ...], list[_CollectionObservation]] = {}
    for observation in observations:
        grouped.setdefault(observation.source_repository_identities, []).append(observation)

    groups = list(grouped.items())
    # Resolve each group's union once. Integer indexes avoid repeatedly hashing
    # long identity tuples for every declared external membership below.
    entry_unions = [
        set().union(*(observation.entries for observation in group))
        for _, group in groups
    ]
    findings: list[CollectionFinding] = []
    for index in sorted(range(len(groups)), key=lambda index: groups[index][0]):
        identities, group = groups[index]
        document_entries = entry_unions[index]
        if len(document_entries) < threshold:
            continue

        identity_set = set(identities)
        external = sorted(identity_set - expected_identities)
        if external:
            status = STATUS_BLOCKED
            reason = "bulk_tree_inventory_explicitly_identifies_external_repository"
        elif not identity_set:
            status = STATUS_UNATTRIBUTED_BULK_INVENTORY
            reason = "bulk_tree_inventory_has_no_reliable_repository_identity"
        else:
            status = STATUS_PASS
            reason = "bulk_tree_inventory_identifies_expected_repository"

        collection_counts = tuple(
            CollectionEntryCount(
                json_path=observation.json_path,
                distinct_entry_count=len(observation.entries),
            )
            for observation in group
        )
        findings.append(
            CollectionFinding(
                json_path=(collection_counts[0].json_path if len(collection_counts) == 1 else "$"),
                distinct_entry_count=len(document_entries),
                source_repository_identities=identities,
                status=status,
                reason=reason,
                collection_entry_counts=collection_counts,
            )
        )

    # Preserve the status, reason and findings of already rejected documents.
    if any(finding.status != STATUS_PASS for finding in findings):
        return tuple(findings)

    external_groups: dict[str, list[int]] = {}
    for index, (identities, _) in enumerate(groups):
        for identity in identities:
            if identity not in expected_identities:
                external_groups.setdefault(identity, []).append(index)

    # External-bearing groups are below threshold (otherwise returned above), so
    # union work is <= threshold * identity declarations, counted in entries.
    # Identities with the same member groups would repeat an identical union.
    seen_groups: set[tuple[int, ...]] = set()
    for identity in sorted(external_groups):
        indexes = tuple(external_groups[identity])
        if len(indexes) < 2 or indexes in seen_groups:
            continue
        seen_groups.add(indexes)
        document_entries = set().union(*(entry_unions[index] for index in indexes))
        if len(document_entries) < threshold:
            continue
        identities = tuple(sorted({value for index in indexes for value in groups[index][0]}))
        collection_counts = tuple(
            CollectionEntryCount(observation.json_path, len(observation.entries))
            for index in indexes for observation in groups[index][1]
        )
        return (
            *findings,
            CollectionFinding(
                json_path="$",
                distinct_entry_count=len(document_entries),
                source_repository_identities=identities,
                status=STATUS_BLOCKED,
                reason="bulk_tree_inventory_explicitly_identifies_external_repository",
                collection_entry_counts=collection_counts,
            ),
        )
    return tuple(findings)


def assess_document(
    document: Any,
    *,
    expected_repository_identities: Sequence[str],
    entry_threshold: int = DEFAULT_ENTRY_THRESHOLD,
) -> GuardResult:
    """Classify one decoded JSON document.

    ``UNATTRIBUTED_BULK_INVENTORY`` is deliberately distinct from ``PASS``.
    A bulk path/OID collection without reliable repository identity cannot
    support a safety claim.  Decoding and parsing failures are classified by
    :func:`assess_path` as ``UNREADABLE`` instead of being conflated with this
    document-level result.
    """

    if entry_threshold < 1:
        raise ValueError("entry_threshold must be at least 1")

    expected = {
        normalized
        for value in expected_repository_identities
        if (normalized := _normalize_repository_identity(value))
    }
    if not expected:
        raise ValueError("at least one non-empty expected repository identity is required")

    observations = _collect_observations(
        document,
        inherited_identities=set(),
        path="$",
    )
    findings = _aggregate_findings(
        observations,
        expected_identities=expected,
        threshold=entry_threshold,
    )

    if any(item.status == STATUS_BLOCKED for item in findings):
        return GuardResult(
            status=STATUS_BLOCKED,
            threshold=entry_threshold,
            findings=findings,
            reason="external_bulk_tree_inventory_detected",
        )
    if any(item.status == STATUS_UNATTRIBUTED_BULK_INVENTORY for item in findings):
        return GuardResult(
            status=STATUS_UNATTRIBUTED_BULK_INVENTORY,
            threshold=entry_threshold,
            findings=findings,
            reason="unattributed_bulk_tree_inventory_detected",
        )
    return GuardResult(
        status=STATUS_PASS,
        threshold=entry_threshold,
        findings=findings,
        reason=("only_expected_repository_bulk_inventories_detected" if findings else "no_bulk_tree_inventory_detected"),
    )


def assess_path(
    path: Path,
    *,
    expected_repository_identities: Sequence[str],
    entry_threshold: int = DEFAULT_ENTRY_THRESHOLD,
) -> GuardResult:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return GuardResult(
            status=STATUS_UNREADABLE,
            threshold=entry_threshold,
            findings=(),
            reason=f"json_unreadable:{type(exc).__name__}",
        )
    return assess_bytes(
        raw,
        expected_repository_identities=expected_repository_identities,
        entry_threshold=entry_threshold,
    )


def assess_bytes(
    raw: bytes,
    *,
    expected_repository_identities: Sequence[str],
    entry_threshold: int = DEFAULT_ENTRY_THRESHOLD,
) -> GuardResult:
    """Classify raw JSON bytes using the same encoding contract as path scans."""

    try:
        document = decode_json_bytes(raw)
    except ValueError as exc:
        return GuardResult(
            status=STATUS_UNREADABLE,
            threshold=entry_threshold,
            findings=(),
            reason=str(exc),
        )
    try:
        return assess_document(
            document,
            expected_repository_identities=expected_repository_identities,
            entry_threshold=entry_threshold,
        )
    except RecursionError:
        # Only JSONC changes: recover the original strict parse reason, while
        # retaining strict JSON's existing classification-recursion behavior.
        try:
            decode_json_bytes(raw, allow_jsonc=False)
        except ValueError as exc:
            return GuardResult(
                status=STATUS_UNREADABLE,
                threshold=entry_threshold,
                findings=(),
                reason=str(exc),
            )
        raise


def _is_zero_oid(value: str) -> bool:
    return bool(value) and set(value) == {"0"} and len(value) in (40, 64)


def parse_pre_push_updates(stream: TextIO) -> tuple[PrePushUpdate, ...]:
    updates: list[PrePushUpdate] = []
    for line_number, raw_line in enumerate(stream, start=1):
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        fields = line.split()
        if len(fields) != 4:
            raise PrePushScanError(
                f"malformed pre-push update at line {line_number}: expected four fields"
            )
        local_ref, local_oid, remote_ref, remote_oid = fields
        if not _OID_PATTERN.fullmatch(local_oid) or not _OID_PATTERN.fullmatch(remote_oid):
            raise PrePushScanError(
                f"malformed pre-push update at line {line_number}: invalid object ID"
            )
        if len(local_oid) != len(remote_oid):
            raise PrePushScanError(
                f"malformed pre-push update at line {line_number}: object ID lengths differ"
            )
        updates.append(PrePushUpdate(local_ref, local_oid.lower(), remote_ref, remote_oid.lower()))
    if not updates:
        raise PrePushScanError("pre-push update stream is empty")
    return tuple(updates)


def _git_object_exists(repository_root: Path, oid: str) -> bool:
    completed = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository_root), "cat-file", "-e", f"{oid}^{{object}}"],
        env=_git_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        check=False,
    )
    return completed.returncode == 0


def _git_environment() -> dict[str, str]:
    # Explicit -C must select the repository; ambient Git selectors and object
    # replacement must not supply a different baseline or blob for a debt entry.
    protected_config_sources = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM",
                                "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("GIT_") or key.upper() in protected_config_sources
           or re.fullmatch(r"GIT_CONFIG_(?:KEY|VALUE)_\d+", key.upper())}
    # Preserve the operator's standard protected config, including explicit
    # safe.directory approvals for shared/mounted repositories, including
    # environment-selected global/system files, intentional system opt-out,
    # and the outer command's protected runtime configuration.
    # These are trusted operator config sources, not repository/object selectors.
    # Do not invent
    # an approval, or discard the approval that let the outer push run.
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0")
    return env


def load_historical_json_debt(
    policy_path: Path, *, repository_root: Path,
    expected_repository_identities: Sequence[str],
) -> HistoricalJsonDebt:
    """Read an operator-installed policy, never an allowance from pushed files.

    Publication and independent review are installation prerequisites, not
    inferred from fields inside the document. The hook's private policy is a
    trusted local operator input, just like its framework-root configuration.
    """
    completed = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository_root), "rev-parse",
         "--path-format=absolute", "--git-common-dir"],
        env=_git_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if completed.returncode:
        raise PrePushScanError("cannot resolve private Git hook policy directory")
    common = Path(completed.stdout.decode("utf-8", errors="strict").strip())
    expected = (common / "hooks" / HISTORICAL_DEBT_FILENAME).resolve()
    if policy_path.is_symlink() or policy_path.resolve() != expected:
        raise PrePushScanError("historical JSON debt policy must be the fixed private hook file")
    try:
        document = decode_json_bytes(policy_path.read_bytes(), allow_jsonc=False)
    except (OSError, ValueError) as exc:
        raise PrePushScanError(f"historical JSON debt policy is unreadable: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {
        "schema", "repository_id", "baseline_commit", "review_reference", "blobs"
    } or document["schema"] != HISTORICAL_DEBT_SCHEMA:
        raise PrePushScanError("invalid historical JSON debt policy schema")
    identity = document["repository_id"]
    expected_ids = {_normalize_repository_identity(item) for item in expected_repository_identities}
    if not isinstance(identity, str) or not _normalize_repository_identity(identity) or _normalize_repository_identity(identity) not in expected_ids:
        raise PrePushScanError("historical JSON debt policy repository identity mismatch")
    baseline = document["baseline_commit"]
    reference = document["review_reference"]
    entries = document["blobs"]
    if not isinstance(baseline, str) or not _OID_PATTERN.fullmatch(baseline) or _is_zero_oid(baseline):
        raise PrePushScanError("invalid historical JSON debt baseline commit")
    if not isinstance(reference, str) or not reference.strip():
        raise PrePushScanError("historical JSON debt policy requires a review reference")
    if not isinstance(entries, list) or not entries or len(entries) > 100:
        raise PrePushScanError("historical JSON debt policy requires 1..100 exact blob entries")
    blobs: list[tuple[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"oid", "path"}:
            raise PrePushScanError("invalid historical JSON debt blob entry")
        oid, path = entry["oid"], entry["path"]
        if not isinstance(oid, str) or not _OID_PATTERN.fullmatch(oid) or _is_zero_oid(oid):
            raise PrePushScanError("invalid historical JSON debt blob object ID")
        if not isinstance(path, str) or not path.casefold().endswith(".json") or "\\" in path or path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")):
            raise PrePushScanError("invalid historical JSON debt blob path")
        if any(item[0] == oid.lower() for item in blobs):
            raise PrePushScanError("duplicate historical JSON debt blob object ID")
        blobs.append((oid.lower(), path))
    return HistoricalJsonDebt(baseline.lower(), reference.strip(), tuple(blobs))


_MIN_REV_LIST_Z = (2, 50)
# Bound actual traversal work rather than the number of commits referring to it.
_COMPAT_MAX_TREE_PATHS = 500_000
_COMPAT_MAX_TREE_BYTES = 256 * 1024 * 1024


def _git_version() -> tuple[int, int, int]:
    """Version-based dispatch: Git < 2.50 silently ignores ``rev-list -z``,
    so the output format cannot be trusted to reveal which parser applies."""

    completed = subprocess.run(
        ["git", "--version"], env=_git_environment(), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=False,
    )
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text)
    if completed.returncode != 0 or match is None:
        raise PrePushScanError(f"cannot determine git version from {text!r}")
    return tuple(int(part or 0) for part in match.groups())  # type: ignore[return-value]


def _parse_nul_rev_list(stdout: bytes) -> list[tuple[str, str | None]]:
    """Parse ``rev-list --objects -z`` (Git >= 2.50) ``<oid>\\0path=<path>\\0`` records."""

    entries: list[tuple[str, str | None]] = []
    current_oid: str | None = None
    for record in stdout.split(b"\0"):
        if not record:
            continue
        if record.startswith(b"path="):
            if current_oid is None:
                raise PrePushScanError("git rev-list emitted a path without an object ID")
            entries.append((current_oid, record[5:].decode("utf-8", errors="surrogateescape")))
            current_oid = None
            continue

        try:
            token = record.decode("ascii", errors="strict")
        except UnicodeDecodeError as exc:
            raise PrePushScanError("git rev-list emitted a non-ASCII object ID record") from exc
        if not _OID_PATTERN.fullmatch(token):
            raise PrePushScanError("git rev-list emitted an invalid object ID record")
        current_oid = token.lower()
    return entries


def _run_rev_list(command: Sequence[str], remote_ref: str) -> bytes:
    completed = subprocess.run(
        list(command),
        env=_git_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PrePushScanError(
            f"git rev-list failed for {remote_ref}: {detail or 'no diagnostic'}"
        )
    return completed.stdout


def _oid_lines(stdout: bytes) -> list[str]:
    oids: list[str] = []
    for line in stdout.split(b"\n"):
        if not line:
            continue
        try:
            token = line.decode("ascii", errors="strict")
        except UnicodeDecodeError as exc:
            raise PrePushScanError("git emitted a non-ASCII object ID record") from exc
        if not _OID_PATTERN.fullmatch(token):
            raise PrePushScanError("git emitted an invalid object ID record")
        oids.append(token.lower())
    return oids


def _object_types(repository_root: Path, oids: Sequence[str]) -> dict[str, str]:
    if not oids:
        return {}
    completed = subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repository_root), "cat-file", "--batch-check"],
        input=b"".join(oid.encode("ascii") + b"\n" for oid in oids),
        env=_git_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise PrePushScanError(f"git cat-file --batch-check failed: {detail or 'no diagnostic'}")
    types: dict[str, str] = {}
    lines = completed.stdout.decode("ascii", errors="replace").splitlines()
    if len(lines) != len(oids):
        raise PrePushScanError("git cat-file --batch-check returned an unexpected record count")
    for requested, line in zip(oids, lines):
        parts = line.split()
        if len(parts) != 3 or parts[0].lower() != requested:
            raise PrePushScanError(f"git cat-file --batch-check returned an invalid record: {line}")
        types[requested] = parts[1]
    return types


def _read_compat_tree(
    stdin: BinaryIO, stdout: BinaryIO, oid: str, bytes_left: int, remote_ref: str,
) -> bytes:
    requested = oid.encode("ascii")
    stdin.write(requested + b"\n")
    stdin.flush()
    header = stdout.readline(128)
    fields = header.split()
    if (not header.endswith(b"\n") or len(fields) != 3 or fields[:2] != [requested, b"tree"]
            or not fields[2].isdigit()):
        raise PrePushScanError(f"git cat-file --batch could not verify tree {oid} for {remote_ref}")
    size = int(fields[2])
    if size > bytes_left:
        raise PrePushScanError(f"compat scan tree-data budget exceeded for {remote_ref}; refusing a partial scan")
    data = stdout.read(size)
    if len(data) != size or stdout.read(1) != b"\n":
        raise PrePushScanError(f"git cat-file --batch returned a truncated tree {oid} for {remote_ref}")
    return data


def _compat_tree_entries(data: bytes, oid_width: int) -> Iterator[tuple[bytes, bytes, str]]:
    cursor = 0
    # Each binary entry is mode + space + name + NUL + a fixed-width object ID.
    while cursor < len(data):
        separator = data.find(b" ", cursor)
        if separator < 0:
            raise PrePushScanError("git cat-file --batch returned an invalid binary tree entry")
        name_end = data.find(b"\0", separator + 1)
        entry_end = name_end + 1 + oid_width
        mode = data[cursor:separator]
        name = data[separator + 1:name_end]
        if (name_end <= separator + 1 or entry_end > len(data) or b"/" in name
                or name in (b".", b"..") or not re.fullmatch(rb"[0-7]{5,6}", mode)):
            raise PrePushScanError("git cat-file --batch returned an invalid binary tree entry")
        object_type = int(mode, 8) & 0o170000
        if object_type == 0o040000:
            kind = b"tree"
        elif object_type in (0o100000, 0o120000):
            kind = b"blob"
        elif object_type == 0o160000:
            kind = b"gitlink"
        else:
            raise PrePushScanError("git cat-file --batch returned an invalid binary tree entry mode")
        yield kind, name, data[name_end + 1:entry_end].hex()
        cursor = entry_end


def _compat_json_blob_candidates(
    repository_root: Path, revisions: Sequence[str], update: PrePushUpdate,
) -> dict[str, set[str]]:
    """Git < 2.50: attribute revision objects to their lossless tree paths.

    The previous recursive ls-tree visited every commit's entire tree. Each
    (tree object, path prefix) produces the exact same entries at the exact
    same paths, so visiting that pair once preserves the same associations.
    A reused tree at a different prefix still has to be walked there. Tree
    entries keep the full path bytes, including newlines, and allow JSON-named
    trees to be rejected by the same object-type check as on the -z path.
    """

    git = ["git", "--no-replace-objects", "-C", str(repository_root)]
    remote_ref = update.remote_ref
    new_objects = _oid_lines(_run_rev_list(
        [*git, "rev-list", "--objects", "--no-object-names", *revisions], remote_ref))
    types = _object_types(repository_root, new_objects)
    new_blobs = {oid for oid, kind in types.items() if kind == "blob"}
    new_named = {oid for oid, kind in types.items() if kind in ("blob", "tree")}
    if not new_named:
        return {}

    roots = _oid_lines(_run_rev_list(
        [*git, "rev-list", "--format=%T", "--no-commit-header", *revisions], remote_ref))
    seen = {(oid, b"") for oid in roots}
    tree_limit_error = f"compat scan tree-path budget exceeded for {remote_ref}; refusing a partial scan"
    if len(seen) > _COMPAT_MAX_TREE_PATHS:
        raise PrePushScanError(tree_limit_error)
    stack = sorted(seen)
    bytes_left = _COMPAT_MAX_TREE_BYTES
    data_limit_error = f"compat scan tree-data budget exceeded for {remote_ref}; refusing a partial scan"
    attributed_blobs: set[str] = set()
    candidates: dict[str, set[str]] = {}
    try:
        with TemporaryFile() as errors, subprocess.Popen(
            [*git, "cat-file", "--batch=%(objectname) %(objecttype) %(objectsize)"], env=_git_environment(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
        ) as batch:
            assert batch.stdin is not None and batch.stdout is not None
            with batch.stdin as stdin, batch.stdout as stdout:
                while stack:
                    tree, prefix = stack.pop()
                    data = _read_compat_tree(stdin, stdout, tree, bytes_left, remote_ref)
                    bytes_left -= len(data)
                    for kind, name, oid in _compat_tree_entries(data, len(tree) // 2):
                        if kind == b"gitlink":
                            continue
                        if oid in new_blobs:
                            attributed_blobs.add(oid)
                        if oid in new_named and name.decode("utf-8", errors="surrogateescape").casefold().endswith(".json"):
                            path = (prefix + name).decode("utf-8", errors="surrogateescape")
                            names = candidates.setdefault(oid, set())
                            if path not in names:
                                bytes_left -= len(prefix) + len(name)
                                if bytes_left < 0:
                                    raise PrePushScanError(data_limit_error)
                                names.add(path)
                        if kind == b"tree":
                            child = oid, prefix + name + b"/"
                            if child not in seen:
                                if len(seen) >= _COMPAT_MAX_TREE_PATHS:
                                    raise PrePushScanError(tree_limit_error)
                                # Count queued path bytes too, including aliases of the same object.
                                bytes_left -= len(child[1])
                                if bytes_left < 0:
                                    raise PrePushScanError(data_limit_error)
                                seen.add(child)
                                stack.append(child)
            if batch.wait() != 0:
                errors.seek(0)
                detail = errors.read(4096).decode("utf-8", errors="replace").strip()
                raise PrePushScanError(f"git cat-file --batch failed for {remote_ref}: {detail or 'no diagnostic'}")
    except OSError as exc:
        raise PrePushScanError(f"git cat-file --batch failed for {remote_ref}: {exc}") from exc
    orphans = new_blobs - attributed_blobs
    if orphans:
        raise PrePushScanError(
            f"compat scan could not attribute {len(orphans)} new blob(s) to a path "
            f"for {remote_ref}; refusing to pass"
        )
    return candidates


def _enumerate_json_blob_candidates(
    repository_root: Path,
    updates: Sequence[PrePushUpdate],
) -> dict[str, set[str]]:
    candidates: dict[str, set[str]] = {}
    use_nul_rev_list: bool | None = None
    for update in updates:
        if _is_zero_oid(update.local_oid):
            continue
        if not _git_object_exists(repository_root, update.local_oid):
            raise PrePushScanError(
                f"local object is unavailable: {update.local_oid} ({update.local_ref})"
            )

        revisions = [update.local_oid]
        if not _is_zero_oid(update.remote_oid):
            if not _git_object_exists(repository_root, update.remote_oid):
                raise PrePushScanError(
                    "remote old object is unavailable locally: "
                    f"{update.remote_oid} ({update.remote_ref}); run git fetch before pushing"
                )
            revisions.append(f"^{update.remote_oid}")

        if use_nul_rev_list is None:
            use_nul_rev_list = _git_version() >= _MIN_REV_LIST_Z
        if use_nul_rev_list:
            stdout = _run_rev_list(
                ["git", "--no-replace-objects", "-C", str(repository_root),
                 "rev-list", "--objects", "-z", *revisions],
                update.remote_ref,
            )
            if stdout and b"\0" not in stdout:
                raise PrePushScanError("rev-list -z output is not NUL-delimited; refusing to scan")
            found = {}
            for oid, path in _parse_nul_rev_list(stdout):
                if path is not None and path.casefold().endswith(".json"):
                    found.setdefault(oid, set()).add(path)
        else:
            found = _compat_json_blob_candidates(repository_root, revisions, update)

        for oid, names in found.items():
            candidates.setdefault(oid, set()).update(names)
    return candidates


def _read_blob_batch(repository_root: Path, oids: Sequence[str]) -> dict[str, bytes]:
    if not oids:
        return {}
    process = subprocess.Popen(
        ["git", "--no-replace-objects", "-C", str(repository_root), "cat-file", "--batch"],
        env=_git_environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    query = b"".join(oid.encode("ascii") + b"\n" for oid in oids)
    stdout, stderr = process.communicate(query)
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise PrePushScanError(f"git cat-file --batch failed: {detail or 'no diagnostic'}")

    blobs: dict[str, bytes] = {}
    offset = 0
    for requested_oid in oids:
        header_end = stdout.find(b"\n", offset)
        if header_end < 0:
            raise PrePushScanError("git cat-file --batch returned a truncated header")
        header = stdout[offset:header_end].decode("ascii", errors="replace")
        offset = header_end + 1
        parts = header.split()
        if len(parts) == 2 and parts[1] == "missing":
            raise PrePushScanError(f"git cat-file reports missing object: {requested_oid}")
        if len(parts) != 3:
            raise PrePushScanError(f"git cat-file returned an invalid header: {header}")
        returned_oid, object_type, size_text = parts
        if returned_oid.lower() != requested_oid.lower():
            raise PrePushScanError(
                f"git cat-file returned unexpected object {returned_oid} for {requested_oid}"
            )
        if object_type != "blob":
            raise PrePushScanError(
                f"JSON path resolves to unsupported Git object type {object_type}: {requested_oid}"
            )
        try:
            size = int(size_text)
        except ValueError as exc:
            raise PrePushScanError(f"git cat-file returned an invalid size: {header}") from exc
        end = offset + size
        if end >= len(stdout) or stdout[end : end + 1] != b"\n":
            raise PrePushScanError(f"git cat-file returned truncated blob bytes: {requested_oid}")
        blobs[requested_oid] = stdout[offset:end]
        offset = end + 1
    if offset != len(stdout):
        raise PrePushScanError("git cat-file --batch returned unexpected trailing bytes")
    return blobs


def scan_pre_push_updates(
    repository_root: Path,
    updates: Sequence[PrePushUpdate],
    *,
    expected_repository_identities: Sequence[str],
    entry_threshold: int = DEFAULT_ENTRY_THRESHOLD,
    historical_debt: HistoricalJsonDebt | None = None,
) -> PrePushScanResult:
    """Assess JSON blobs in the per-ref newly-reachable object union."""

    candidates = _enumerate_json_blob_candidates(repository_root, updates)
    if historical_debt is not None:
        baseline_type = subprocess.run(
            ["git", "--no-replace-objects", "-C", str(repository_root), "cat-file",
             "-t", historical_debt.baseline_commit],
            env=_git_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
        )
        if baseline_type.returncode or baseline_type.stdout.strip() != b"commit":
            raise PrePushScanError("historical JSON debt baseline must be an available commit object")
        for update in updates:
            if _is_zero_oid(update.local_oid):
                continue
            completed = subprocess.run(
                ["git", "--no-replace-objects", "-C", str(repository_root), "merge-base",
                 "--is-ancestor", historical_debt.baseline_commit, update.local_oid],
                env=_git_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            )
            if completed.returncode:
                raise PrePushScanError("historical JSON debt baseline is not an available ancestor of every pushed tip")
        baseline_candidates = _enumerate_json_blob_candidates(repository_root, (
            PrePushUpdate("approved-baseline", historical_debt.baseline_commit,
                          "approved-baseline", "0" * len(historical_debt.baseline_commit)),
        ))
        for oid, path in historical_debt.blobs:
            if path not in baseline_candidates.get(oid, set()):
                raise PrePushScanError(f"historical JSON debt blob/path is absent from baseline history: {oid} {path}")
        debt_bytes = _read_blob_batch(repository_root, [oid for oid, _ in historical_debt.blobs])
        for oid, _path in historical_debt.blobs:
            try:
                decode_json_bytes(debt_bytes[oid], allow_jsonc=False)
            except ValueError:
                continue
            else:
                raise PrePushScanError(f"historical JSON debt entry is not UNREADABLE: {oid}")
    ordered_oids = sorted(candidates)
    blobs = _read_blob_batch(repository_root, ordered_oids)
    assessments = tuple(
        BlobAssessment(
            oid=oid,
            path=sorted(candidates[oid])[0],
            result=assess_bytes(
                blobs[oid],
                expected_repository_identities=expected_repository_identities,
                entry_threshold=entry_threshold,
            ),
        )
        for oid in ordered_oids
    )
    if historical_debt is not None:
        debt_oids = {oid for oid, _path in historical_debt.blobs}
        assessments = tuple(
            BlobAssessment(item.oid, item.path, GuardResult(
                STATUS_ACKNOWLEDGED_UNREADABLE, item.result.threshold, (),
                f"historical_parse_failure; baseline={historical_debt.baseline_commit}; review={historical_debt.review_reference}",
            )) if item.oid in debt_oids and item.result.status == STATUS_UNREADABLE else item
            for item in assessments
        )
    return PrePushScanResult(
        update_count=len(updates),
        json_blob_count=len(ordered_oids),
        assessments=assessments,
    )


def _format_human(path: Path, result: GuardResult) -> str:
    lines = [
        f"file: {path}",
        f"status: {result.status}",
        f"reason: {result.reason}",
        f"entry_threshold: {result.threshold}",
    ]
    for finding in result.findings:
        identities = ",".join(finding.source_repository_identities) or "<unknown>"
        lines.append(
            "finding: "
            f"path={finding.json_path} entries={finding.distinct_entry_count} "
            f"repositories={identities} status={finding.status} reason={finding.reason}"
        )
        for collection in finding.collection_entry_counts:
            lines.append(
                "collection: "
                f"path={collection.json_path} entries={collection.distinct_entry_count}"
            )
    return "\n".join(lines)


def _result_exit_code(results: Iterable[GuardResult]) -> int:
    statuses = {result.status for result in results}
    if STATUS_BLOCKED in statuses:
        return 1
    if STATUS_UNATTRIBUTED_BULK_INVENTORY in statuses:
        return 3
    if STATUS_UNREADABLE in statuses:
        return 2
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Classify JSON files for externally identified bulk Git-tree inventories."
    )
    parser.add_argument("files", nargs="*", type=Path)
    identity_group = parser.add_mutually_exclusive_group(required=True)
    identity_group.add_argument(
        "--repository-id",
        action="append",
        dest="repository_ids",
        help="Expected repository identity; repeat for exact aliases such as owner/name and URL.",
    )
    identity_group.add_argument(
        "--identity-config",
        type=Path,
        help="Shared repository identity configuration used by CI and pre-push.",
    )
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--historical-json-debt-policy", type=Path,
                        help="Operator-installed private hook policy for exact historical unreadable blobs.")
    parser.add_argument(
        "--pre-push-updates",
        action="store_true",
        help="Read pre-push updated-ref pairs from stdin and scan raw Git object bytes.",
    )
    parser.add_argument("--entry-threshold", type=int, default=DEFAULT_ENTRY_THRESHOLD)
    parser.add_argument("--format", choices=("human", "json"), default="human")
    args = parser.parse_args(argv)

    try:
        repository_ids = (
            load_repository_identities(args.identity_config, repository_root=args.repo_root)
            if args.identity_config is not None
            else tuple(args.repository_ids)
        )
    except IdentityConfigError as exc:
        print(f"status: ERROR\nreason: {exc}", file=sys.stderr)
        return SCANNER_ERROR_EXIT

    if args.pre_push_updates:
        if args.files:
            parser.error("file paths cannot be combined with --pre-push-updates")
        try:
            updates = parse_pre_push_updates(sys.stdin)
            debt = load_historical_json_debt(
                args.historical_json_debt_policy, repository_root=args.repo_root,
                expected_repository_identities=repository_ids,
            ) if args.historical_json_debt_policy is not None else None
            scan = scan_pre_push_updates(
                args.repo_root,
                updates,
                expected_repository_identities=repository_ids,
                entry_threshold=args.entry_threshold,
                historical_debt=debt,
            )
        except PrePushScanError as exc:
            print(f"status: ERROR\nreason: {exc}", file=sys.stderr)
            return SCANNER_ERROR_EXIT

        exit_code = _result_exit_code(item.result for item in scan.assessments)
        if exit_code == 0:
            for item in scan.assessments:
                if item.result.status == STATUS_ACKNOWLEDGED_UNREADABLE:
                    print(f"blob: {item.oid}\n" + _format_human(Path(item.path), item.result))
            print(
                "pre-push external tree inventory guard passed: "
                f"updates={scan.update_count} json_blobs={scan.json_blob_count}"
            )
            return 0
        if args.format == "json":
            print(
                json.dumps(
                    [asdict(item) for item in scan.assessments if item.result.status != STATUS_PASS],
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                "\n\n".join(
                    f"blob: {item.oid}\n" + _format_human(Path(item.path), item.result)
                    for item in scan.assessments
                    if item.result.status != STATUS_PASS
                )
            )
        return exit_code

    if args.historical_json_debt_policy is not None:
        parser.error("historical JSON debt policy is only allowed with --pre-push-updates")
    if not args.files:
        parser.error("at least one JSON file is required unless --pre-push-updates is used")

    results = [
        (
            path,
            assess_path(
                path,
                expected_repository_identities=repository_ids,
                entry_threshold=args.entry_threshold,
            ),
        )
        for path in args.files
    ]

    if args.format == "json":
        print(
            json.dumps(
                [{"file": str(path), **asdict(result)} for path, result in results],
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print("\n\n".join(_format_human(path, result) for path, result in results))

    return _result_exit_code(result for _, result in results)


if __name__ == "__main__":
    raise SystemExit(main())
