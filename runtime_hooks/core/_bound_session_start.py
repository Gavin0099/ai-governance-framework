"""Provider-neutral creation of a consumer-root-bound session identity; never runs closeout."""
from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path
from typing import BinaryIO

from runtime_hooks.core._git_environment import isolated_git_environment
from runtime_hooks.core._canonical_closeout import (
    _ROOT_BOUND_SOURCE_BY_PROVIDER,
    _write_current_session_id_payload,
    read_session_envelope,
    write_session_envelope,
)

_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
_RESERVED_DEVICE = re.compile(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", re.IGNORECASE)
MEMORY_DELIVERY_OPT_IN = b"enabled\n"
MEMORY_DELIVERY_PLATFORMS = ("codex", "claude", "copilot", "vscode", "antigravity")
PROFILE_PATH = Path(".governance/profile.json")
MAX_PROJECTION_CHARS = 600


def _plain_path_stat(path: Path, predicate) -> os.stat_result | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not predicate(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError(f"Expected a plain local path: {path}")
    return info


def profile_directory_stat(root: Path, expected: os.stat_result | None = None) -> os.stat_result | None:
    """Check the selector's parent under the canonical worktree root."""
    directory = root / PROFILE_PATH.parent
    info = _plain_path_stat(directory, stat.S_ISDIR)
    if expected is not None and (info is None or not os.path.samestat(info, expected)):
        raise ValueError("Profile directory changed during access")
    if info is not None and directory.resolve(strict=True) != directory:
        raise ValueError("Profile directory is redirected")
    return info


def _open_checked_file(path: Path, expected: os.stat_result) -> BinaryIO:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, expected):
            raise ValueError(f"File changed during access: {path}")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def read_profile_config(
    root: Path, limit: int, *, directory: os.stat_result | None = None,
) -> bytes | None:
    if directory is None:
        root = root.resolve(strict=True)
    parent = profile_directory_stat(root, directory)
    if parent is None:
        return None
    path = root / PROFILE_PATH
    info = _plain_path_stat(path, stat.S_ISREG)
    profile_directory_stat(root, parent)
    if info is None:
        return None
    with _open_checked_file(path, info) as stream:
        profile_directory_stat(root, parent)
        return stream.read(limit)


def compact_projection_limit(root: Path) -> int | None:
    """Return the Compact limit or None for Full, propagating invalid-selector errors."""
    # Legacy installations may ship only the root-bound identity helper.
    try:
        from governance_tools.governance_profile import load_profile
    except ImportError as exc:
        if read_profile_config(root, 0) is None:
            return None
        raise ValueError("Profile configuration exists without a supported profile reader") from exc
    return load_profile(root).max_projection_chars


def git_toplevel(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute() or not path.is_dir():
        raise ValueError("An existing absolute project root is required")
    result = subprocess.run(["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(path), "rev-parse", "--show-toplevel"],
                            capture_output=True, text=True, encoding="utf-8", check=True, timeout=5,
                            env=isolated_git_environment())
    return Path(result.stdout.strip()).resolve()


def _worktree_git_dir(project_root: Path) -> Path:
    root = project_root.resolve(strict=True)
    direct = root / ".git"
    if direct.is_symlink() or direct.resolve() != direct:
        raise ValueError("Git worktree metadata path is redirected")
    if direct.is_dir() and (direct / "HEAD").is_file():
        return direct
    if not direct.is_file():
        raise ValueError("Memory delivery requires the exact Git worktree root")
    environment = isolated_git_environment()
    result = subprocess.run(
        ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root), "rev-parse", "--show-toplevel", "--absolute-git-dir"],
        capture_output=True, text=True, encoding="utf-8", check=True, timeout=5, env=environment,
    )
    lines = result.stdout.splitlines()
    if len(lines) != 2 or Path(lines[0]).resolve() != root:
        raise ValueError("Memory delivery requires the exact Git worktree root")
    git_dir = Path(lines[1])
    if not git_dir.is_absolute() or not git_dir.is_dir() or git_dir.resolve() != git_dir:
        raise ValueError("Git worktree metadata path is redirected or unavailable")
    return git_dir


def _memory_delivery_file(git_dir: Path, platform: str) -> Path:
    if platform not in MEMORY_DELIVERY_PLATFORMS:
        raise ValueError("Unsupported SessionStart memory delivery platform")
    path = git_dir / f"ai-governance-memory-delivery-{platform}"
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Memory delivery opt-in path is redirected or unavailable")
    return path


def memory_delivery_opt_in_path(project_root: Path, platform: str) -> Path:
    """Resolve the local switch under this worktree's own Git metadata."""
    return _memory_delivery_file(_worktree_git_dir(project_root), platform)


def read_memory_delivery_opt_in(path: Path) -> bool:
    info = _plain_path_stat(path, stat.S_ISREG)
    if info is None:
        return False
    with _open_checked_file(path, info) as stream:
        if stream.read(len(MEMORY_DELIVERY_OPT_IN) + 1) != MEMORY_DELIVERY_OPT_IN:
            raise ValueError("Unrecognized memory delivery opt-in file; preserve it for manual resolution")
    return True


def has_memory_delivery_opt_in(project_root: Path, platform: str) -> bool:
    """Optional context stays off when local configuration cannot be proven."""
    try:
        if compact_projection_limit(project_root) is not None:
            return platform in (*MEMORY_DELIVERY_PLATFORMS, "gemini")
        if platform == "gemini":
            return False  # Gemini has no legacy Git metadata marker.
        return read_memory_delivery_opt_in(memory_delivery_opt_in_path(project_root, platform))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def configured_memory_delivery_opt_ins(project_root: Path) -> dict[str, Path]:
    try:
        git_dir = _worktree_git_dir(project_root)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return {}
    configured = {}
    for platform in MEMORY_DELIVERY_PLATFORMS:
        try:
            path = _memory_delivery_file(git_dir, platform)
            if read_memory_delivery_opt_in(path):
                configured[platform] = path
        except (OSError, ValueError, RuntimeError):
            continue
    return configured


def establish_bound_session(
    sid: object,
    project_root: Path,
    cwd: object,
    *,
    provider: str,
    lock_name: str,
    require_existing: bool = False,
) -> dict:
    """Create or preserve one root-bound envelope; existing identity is never rebound."""
    if not isinstance(sid, str) or not _SAFE_SESSION_ID.fullmatch(sid) or _RESERVED_DEVICE.fullmatch(sid):
        raise ValueError("Missing or unsafe session_id; identity is never generated here")
    expected = project_root.resolve()
    if not isinstance(cwd, str) or git_toplevel(cwd) != expected or git_toplevel(str(expected)) != expected:
        raise ValueError("Payload cwd and installed project root do not match")
    session_dir = expected / "artifacts/runtime/sessions" / sid
    # Reject redirected artifact directories before any write.
    if session_dir.resolve() != session_dir:
        raise ValueError("Session artifact path escapes project root")
    marker = expected / "artifacts/runtime/.current-session-id"
    if marker.resolve() != marker:
        raise ValueError("Session pointer escapes project root")
    envelope_path = session_dir / "session-envelope.json"
    if envelope_path.resolve() != envelope_path:
        raise ValueError("Envelope path escapes project root")
    if not envelope_path.exists() and require_existing:
        raise ValueError("Existing envelope required for resume/compact; no start time invented")
    # Reject known invalid/wrong-root identity before even creating a lock.
    # Re-read under exclusion below so this preflight is not a TOCTOU authority.
    if envelope_path.exists() and read_session_envelope(sid, expected) is None:
        raise ValueError("Existing envelope is invalid; refusing to overwrite")
    if (not envelope_path.exists()
            and (expected / "artifacts/runtime/closeout-completions" / f"{sid}.json").exists()):
        raise ValueError("Completion marker exists without envelope")
    session_dir.mkdir(parents=True, exist_ok=True)
    # Serialize creation; existing v1.0/v1.1 identity is never migrated or rebound.
    lock = session_dir / lock_name
    try:
        fd = lock.open("x", encoding="utf-8")
    except FileExistsError as exc:
        raise ValueError("SessionStart already running; retry without resetting identity") from exc
    try:
        with fd:
            envelope = read_session_envelope(sid, expected)
            if envelope_path.exists() and envelope is None:
                raise ValueError("Existing envelope is invalid; refusing to overwrite")
            if envelope is None:
                # Completion without identity is inconsistent, never repair it implicitly.
                if (expected / "artifacts/runtime/closeout-completions" / f"{sid}.json").exists():
                    raise ValueError("Completion marker exists without envelope")
                envelope = write_session_envelope(
                    sid, expected, provider=provider, bound_consumer_root=expected,
                )
                status = "created"
            else:
                existing = envelope.get("provider")
                if existing in _ROOT_BOUND_SOURCE_BY_PROVIDER and existing != provider:
                    raise ValueError("Session identity belongs to another provider; refusing to adopt it")
                _write_current_session_id_payload(sid, marker)
                status = "preserved"
    finally:
        lock.unlink()
    return {"status": status, "session_id": sid, "project_root": str(expected),
            "session_envelope_path": envelope["artifact_path"],
            "envelope_schema_version": envelope["schema_version"]}
