"""Preflight for candidate-bound evidence staged in controller memory."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from governance_tools.mission_grant import _unique_json, _reject_json_constant


def evidence_refs(value):
    from governance_tools.orchestrator_status import _relative_parts

    if not isinstance(value, list) or len(value) > 16:
        raise ValueError("review evidence references must be a bounded list")
    for ref in value:
        if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\.json", ref):
            raise ValueError("invalid review evidence reference")
        _relative_parts(ref)
    names = {ref.casefold() for ref in value}
    if len(names) != len(value) or "manifest.json" in names:
        raise ValueError("duplicate or reserved review evidence reference")
    return value


EVIDENCE_ONLY_REASON = "Supplemental evidence required."
EVIDENCE_ONLY_BLOCK = "evidence_only"
_MAX_ARTIFACT_BYTES = 128_000
_HOLD_MARKER = re.compile(
    r"\b(?:hold|stop|blocked|block|denied|security|human|owner|scope|grant|policy|authorization|approval|revok\w*)\b",
    re.IGNORECASE,
)
_HOLD_STATUS = re.compile(r"^(?:hold|stop|blocked|denied|revoked)$", re.IGNORECASE)
_APPROVAL = r"(?:human|manual|owner|security)(?: (?:human|manual|owner|security))* (?:decision|approval|authorization|review)"
_PENDING_AUTHORITY = r"(?:(?:human|security)\b|approval\b|" + _APPROVAL + ")"
_AUTHORITY_REASON = (
    rf"{_APPROVAL} (?:is )?(?:required|pending|needed|remains pending)"
    rf"|(?:requires?|awaiting|pending|needs?) (?:an? )?{_PENDING_AUTHORITY}"
    rf"|(?:requires?|awaiting|pending|needs?) [^.;!?\n]*?\band (?:an? )?{_PENDING_AUTHORITY}"
    r"|(?:security|human|owner|policy|scope|authorization|approval) hold"
    r"|blocked by (?:security|policy|scope|human|owner)"
    r"|(?:grant|authorization|approval) (?:was |is )?(?:denied|revoked)"
)
_HOLD_REASON = re.compile(
    rf"\b(?:{_AUTHORITY_REASON}|remains pending|on hold|access denied)\b",
    re.IGNORECASE,
)
_NEGATED_HOLD = re.compile(
    rf"\b(?:no {_APPROVAL} (?:is )?(?:required|pending|needed)"
    rf"|{_APPROVAL} is not (?:required|pending|needed)"
    rf"|no pending {_PENDING_AUTHORITY}"
    r"|no (?:security|human|owner|policy|scope|authorization|approval|grant|controller) hold"
    r"|not (?:on hold|blocked by (?:security|policy|scope|human|owner)))\b",
    re.IGNORECASE,
)
_CAMEL_CASE = re.compile(r"([a-z])([A-Z])")
_AUTHORITY_LABEL = re.compile(
    r"\b(?:security|human|manual|owner|policy|scope|grant|authorization|approval|controller|revoked)\b",
    re.IGNORECASE,
)
_ROUTE_AUTHORITY_REASON = re.compile(
    rf"\b(?:{_AUTHORITY_REASON.replace('human|security', 'human (?:sign off|intervention|escalation)|security')}|(?:grant|controller) hold"
    r"|(?:grant|scope) (?:is )?(?:blocked|denied|expired|revoked))\b",
    re.IGNORECASE,
)


def authority_hold(*records, allow_evidence_only=True):
    """Inspect controller state and carrier metadata independently of reviewer fields."""
    for record in records:
        if record.get("hold_reason"):
            return str(record["hold_reason"])
        for key, value in record.items():
            if key in {"authority", "advance", "audit", "admission", "mission_grant", "controller"}:
                if isinstance(value, dict) and (reason := authority_hold(value, allow_evidence_only=allow_evidence_only)):
                    return reason
            if key == "block_class":
                if not allow_evidence_only or value != EVIDENCE_ONLY_BLOCK:
                    return str(value or key)
            elif key in {"reason", "status", "decision"}:
                if isinstance(value, str):
                    normalized = " ".join(re.sub(r"\bhuman[-_\s]+readable\b", "humanreadable", value, flags=re.IGNORECASE).replace("_", " ").replace("-", " ").split())
                    if (_HOLD_STATUS.fullmatch(normalized)
                            or _HOLD_REASON.search(_NEGATED_HOLD.sub("", normalized))):
                        return value
            elif isinstance(value, bool) and (key.endswith("_approved") or key in {"scope_allowed", "grant_allowed"}):
                if not value:
                    return key
            elif isinstance(value, bool) and (key.endswith(("_hold", "_blocked")) or key.startswith("requires_human_")):
                if value:
                    return key
            elif value:
                label = re.sub(r"[^A-Za-z]", " ", _CAMEL_CASE.sub(r"\1 \2", key))
                if _HOLD_MARKER.search(label):
                    return str(value) if isinstance(value, str) else key
    return None


def evidence_request(result):
    if (result.get("verdict") != "BLOCKED" or result.get("reason_code") != "evidence_required"
            or result.get("findings") != []):
        return None
    try:
        return evidence_refs(result.get("missing_evidence")) or None
    except ValueError:
        return None


def evidence_gap(result):
    # An exact reason leaves no room for an additional natural-language blocker.
    if result.get("reason") != EVIDENCE_ONLY_REASON:
        return None
    metadata = {key: value for key, value in result.items() if key not in {"reason", "verdict"}}
    return None if authority_hold(metadata) else evidence_request(result)


def evidence_only_attempt(attempt):
    return (attempt.get("status") == "HOLD" and attempt.get("review_decision") == "BLOCKED"
            and attempt.get("block_class") == EVIDENCE_ONLY_BLOCK and "evidence_gap" in attempt
            and not authority_hold({key: value for key, value in attempt.items() if key != "status"}))


def recovery_hold(state):
    return authority_hold(state, allow_evidence_only=False) or next(
        (reason for attempt in state.get("advance", {}).get("attempts", [])
         if (reason := _attempt_authority_hold(attempt))),
        None,
    )


def _attempt_authority_hold(attempt):
    # A route outcome may block its dependents without blocking the mission.
    metadata = {}
    for key, value in attempt.items():
        if key in {"reason", "hold_reason", "block_class", "status", "decision"}:
            if not isinstance(value, str):
                continue
            normalized = " ".join(value.replace("_", " ").replace("-", " ").split())
            if key == "block_class" and _AUTHORITY_LABEL.search(normalized):
                return value
            normalized = re.sub(r"\bhuman\s+readable\b", "humanreadable", normalized, flags=re.IGNORECASE)
            if normalized.casefold() == "revoked" or _ROUTE_AUTHORITY_REASON.search(
                    _NEGATED_HOLD.sub("", normalized)):
                return value
        elif (key in {"authority", "advance", "audit", "admission", "mission_grant", "controller"}
              or _AUTHORITY_LABEL.search(re.sub(r"[^A-Za-z]", " ", _CAMEL_CASE.sub(r"\1 \2", key)))):
            metadata[key] = value
    return authority_hold(metadata, allow_evidence_only=False)


def review_acceptance_hold(state, *records):
    """Give controller and bound review evidence precedence over acceptance."""
    return recovery_hold(state) or authority_hold(*records, allow_evidence_only=False)


def read_controller_file(path, root):
    """Read an unaliased regular file beneath a trusted directory."""
    if (not path.is_absolute() or not root.is_absolute() or not path.is_relative_to(root)
            or path == root or ".." in path.parts or path.resolve(strict=True) != path):
        raise ValueError("redirected or uncontained controller file")
    opener = _windows_opener if os.name == "nt" else _posix_opener
    with opener(path.parent, root) as read:
        return read(path.name, limit=None)[0]


def _read_fd(fd, limit):
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("review evidence must be an unaliased regular file")
    if limit is not None and info.st_size > limit:
        raise ValueError("review evidence exceeds the preflight size limit")
    with os.fdopen(fd, "rb", closefd=False) as stream:
        data = stream.read() if limit is None else stream.read(limit + 1)
    if (limit is not None and len(data) > limit) or os.fstat(fd).st_nlink != 1:
        raise ValueError("review evidence size or link count changed")
    return data, hashlib.sha256(data).hexdigest()


@contextmanager
def _posix_opener(directory, root):
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):
        raise ValueError("safe review evidence opening is unavailable")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in (*root.parts[1:], *directory.relative_to(root).parts):
            previous, parent = parent, None
            try:
                parent = os.open(component, flags, dir_fd=previous)
            finally:
                os.close(previous)

        def read(name, *, limit=_MAX_ARTIFACT_BYTES):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                return _read_fd(fd, limit)
            finally:
                os.close(fd)

        yield read
    finally:
        if parent is not None:
            os.close(parent)


@contextmanager
def _windows_opener(directory, root):
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt

    class UnicodeString(c.Structure):
        _fields_ = [("length", w.USHORT), ("capacity", w.USHORT), ("buffer", w.LPWSTR)]

    class ObjectAttributes(c.Structure):
        _fields_ = [("length", w.ULONG), ("root", w.HANDLE), ("name", c.POINTER(UnicodeString)),
                    ("flags", w.ULONG), ("security", c.c_void_p), ("quality", c.c_void_p)]

    class IoStatus(c.Structure):
        _fields_ = [("status_or_pointer", c.c_void_p), ("information", c.c_size_t)]

    class AttributeTag(c.Structure):
        _fields_ = [("attributes", w.DWORD), ("tag", w.DWORD)]

    kernel = c.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800)
    ntdll = c.WinDLL("ntdll.dll", winmode=0x800)
    kernel.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    kernel.CreateFileW.restype = w.HANDLE
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle.restype = w.BOOL
    kernel.GetFileInformationByHandleEx.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.GetFileInformationByHandleEx.restype = w.BOOL
    ntdll.NtOpenFile.argtypes = [c.POINTER(w.HANDLE), w.ULONG, c.POINTER(ObjectAttributes),
                                 c.POINTER(IoStatus), w.ULONG, w.ULONG]
    ntdll.NtOpenFile.restype = w.LONG
    ntdll.RtlNtStatusToDosError.argtypes = [w.LONG]
    ntdll.RtlNtStatusToDosError.restype = w.ULONG

    traverse = 0x001000A0  # SYNCHRONIZE | FILE_READ_ATTRIBUTES | FILE_TRAVERSE
    read_data = 0x00100081  # SYNCHRONIZE | FILE_READ_ATTRIBUTES | FILE_READ_DATA
    directory_share = 3  # read/write sharing, pin against rename/delete
    open_reparse_point = 0x00200000
    backup_semantics = 0x02000000
    dont_reparse_case_insensitive = 0x1040
    synchronous_nonalert = 0x20

    def check_attributes(handle, directory_expected):
        tag = AttributeTag()
        if not kernel.GetFileInformationByHandleEx(handle, 9, c.byref(tag), c.sizeof(tag)):
            raise c.WinError(c.get_last_error())
        if (tag.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or bool(tag.attributes & stat.FILE_ATTRIBUTE_DIRECTORY) != directory_expected):
            raise ValueError("redirected review evidence path or unexpected file type")

    def open_relative(parent, component, is_directory):
        name_buffer = c.create_unicode_buffer(component)
        length = len(component.encode("utf-16-le"))
        name = UnicodeString(length, length + 2, c.cast(name_buffer, w.LPWSTR))
        attributes = ObjectAttributes(c.sizeof(ObjectAttributes), parent, c.pointer(name),
                                      dont_reparse_case_insensitive, None, None)
        handle = w.HANDLE()
        kind = 1 if is_directory else 0x40  # FILE_DIRECTORY_FILE or FILE_NON_DIRECTORY_FILE
        status = ntdll.NtOpenFile(c.byref(handle), traverse if is_directory else read_data,
                                  c.byref(attributes), c.byref(IoStatus()), directory_share if is_directory else 1,
                                  kind | synchronous_nonalert | open_reparse_point)
        if status < 0:
            raise c.WinError(ntdll.RtlNtStatusToDosError(status))
        return handle.value

    with ExitStack() as stack:
        # Walk from the volume root so even the approved controller root is pinned.
        parent = kernel.CreateFileW(root.anchor, traverse, directory_share, None, 3,
                                    backup_semantics | open_reparse_point, None)
        if parent in (None, c.c_void_p(-1).value):
            raise c.WinError(c.get_last_error())
        stack.callback(kernel.CloseHandle, parent)
        check_attributes(parent, True)
        for component in directory.parts[1:]:
            parent = open_relative(parent, component, True)
            stack.callback(kernel.CloseHandle, parent)
            check_attributes(parent, True)

        def read(name, *, limit=_MAX_ARTIFACT_BYTES):
            handle = open_relative(parent, name, False)
            try:
                check_attributes(handle, False)
                fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            except BaseException:
                kernel.CloseHandle(handle)
                raise
            try:
                return _read_fd(fd, limit)
            finally:
                os.close(fd)

        yield read


def _object(raw):
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_json, parse_constant=_reject_json_constant)
    if not isinstance(obj, dict):
        raise ValueError("review evidence must be a JSON object")
    return obj


def preflight(directory, *, required, target, head, root=None):
    """Return the verified artifact hashes and text snapshot.

    The approved route supplies the exact file allowlist. The manifest and each
    artifact independently carry the expected patch digest and base HEAD.
    """
    from governance_tools.orchestrator_status import SHA256, TARGET

    required = evidence_refs(required)
    if not SHA256.fullmatch(target) or not TARGET.fullmatch(head):
        raise ValueError("review evidence needs an exact patch and HEAD")
    directory = Path(directory)
    root = Path(root) if root is not None else Path(directory.anchor)
    if (not directory.is_absolute() or not directory.is_relative_to(root)
            or any(part == ".." or ":" in part for part in directory.parts[1:])):
        raise ValueError("review evidence must be beneath the trusted root")
    opener = _windows_opener if os.name == "nt" else _posix_opener
    with opener(directory, root) as read:
        return _preflight(read, required, target, head)


def _preflight(read, required, target, head):
    binding = {"candidate_sha256": target, "head": head}
    manifest = _object(read("manifest.json")[0])
    if (manifest.keys() != {*binding, "artifacts"} or any(manifest[key] != value for key, value in binding.items())
            or not isinstance(manifest["artifacts"], dict) or set(manifest["artifacts"]) != set(required)):
        raise ValueError("review manifest differs from the candidate or required artifact list")
    hashes, contents = {}, {}
    for ref in required:
        raw, digest = read(ref)
        if manifest["artifacts"][ref] != digest:
            raise ValueError(f"review evidence SHA-256 mismatch: {ref}")
        artifact = _object(raw)
        if (artifact.keys() != {*binding, "text"} or any(artifact[key] != value for key, value in binding.items())
                or not isinstance(artifact["text"], str) or not artifact["text"].strip() or "\x00" in artifact["text"]):
            raise ValueError(f"review evidence does not bind the exact candidate: {ref}")
        artifact["text"].encode("utf-8")
        hashes[ref] = digest
        contents[ref] = artifact["text"]
    return hashes, contents


def evidence_digest(hashes):
    return hashlib.sha256(json.dumps(hashes, sort_keys=True).encode("utf-8")).hexdigest()
