"""Select the repo-local working-state profile independently of gate policy."""
from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
from typing import Iterator, NamedTuple

from runtime_hooks.core._bound_session_start import (
    MAX_PROJECTION_CHARS,
    PROFILE_PATH,
    git_toplevel,
    profile_directory_stat,
    read_profile_config,
)

_MAX_CONFIG_BYTES = 4096
_PROFILE_LOCK = PROFILE_PATH.with_suffix(".lock").name


class _ProfileDirectory(NamedTuple):
    path: Path
    fd: int | None
    verify_lock: Callable[[int], None] | None = None

    def entry(self, name: str) -> str | Path:
        return name if self.fd is not None else self.path / name

    def open(self, name: str, flags: int) -> int:
        return os.open(self.entry(name), flags | getattr(os, "O_BINARY", 0), 0o600, dir_fd=self.fd)

    def read(self, limit: int) -> bytes | None:
        name = PROFILE_PATH.name
        path = self.entry(name)
        try:
            info = os.stat(path, dir_fd=self.fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if (not stat.S_ISREG(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Expected a plain local path: {path}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(self.open(name, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(opened, info):
                raise ValueError(f"File changed during access: {path}")
            return stream.read(limit)

    def replace(self, source: str, target: str) -> None:
        os.replace(self.entry(source), self.entry(target), src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def unlink(self, name: str) -> None:
        os.unlink(self.entry(name), dir_fd=self.fd)


@contextmanager
def _windows_directory_handle(path: Path) -> Iterator[Callable[[int], None]]:
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class FileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation_time", wintypes.FILETIME),
            ("access_time", wintypes.FILETIME),
            ("write_time", wintypes.FILETIME),
            ("volume_serial", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel.CreateFileW
    create_file.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    )
    create_file.restype = wintypes.HANDLE
    file_information = kernel.GetFileInformationByHandle
    file_information.argtypes = (wintypes.HANDLE, ctypes.POINTER(FileInformation))
    file_information.restype = wintypes.BOOL
    final_path = kernel.GetFinalPathNameByHandleW
    final_path.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    final_path.restype = wintypes.DWORD
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    close_handle.restype = wintypes.BOOL

    text = str(path)
    if not text.startswith("\\\\?\\"):
        text = "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text
    file_list_directory = 0x0001
    share_read_write = 0x0001 | 0x0002  # Omit FILE_SHARE_DELETE for the entire transaction.
    open_existing = 3
    backup_semantics = 0x02000000
    open_reparse_point = 0x00200000
    handle = create_file(
        text, file_list_directory, share_read_write, None, open_existing,
        backup_semantics | open_reparse_point, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    def verify_plain_directory() -> None:
        info = FileInformation()
        if not file_information(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if (not info.attributes & stat.FILE_ATTRIBUTE_DIRECTORY
                or info.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Expected a plain local directory: {path}")
    def resolve_handle_path(file_handle: int) -> Path:
        size = final_path(file_handle, None, 0, 0)
        if not size:
            raise ctypes.WinError(ctypes.get_last_error())
        resolved = ctypes.create_unicode_buffer(size)
        length = final_path(file_handle, resolved, size, 0)
        if not length:
            raise ctypes.WinError(ctypes.get_last_error())
        if length >= size:
            raise ValueError("Final path changed during access")
        return Path(resolved.value)

    try:
        verify_plain_directory()
        resolved_directory = resolve_handle_path(handle)
        if resolved_directory != Path(text):
            raise ValueError("Profile directory changed during access")

        def verify_lock(descriptor: int) -> None:
            # The directory can acquire a reparse point while still empty.
            verify_plain_directory()
            resolved_lock = resolve_handle_path(msvcrt.get_osfhandle(descriptor))
            if str(resolved_lock) != str(resolved_directory / _PROFILE_LOCK):
                raise ValueError("Profile lock resolved outside its expected path")

        yield verify_lock
    finally:
        close_handle(handle)


@contextmanager
def _pin_profile_directory(root: Path, expected: os.stat_result) -> Iterator[_ProfileDirectory]:
    path = root / PROFILE_PATH.parent
    if os.name == "nt":
        with _windows_directory_handle(path) as verify_lock:
            profile_directory_stat(root, expected)
            yield _ProfileDirectory(path, None, verify_lock)
        return

    # CPython advertises renameat through os.rename, even though os.replace uses it too.
    if not (
        {os.open, os.stat, os.unlink} <= os.supports_dir_fd
        and (os.replace in os.supports_dir_fd or os.rename in os.supports_dir_fd)
        and hasattr(os, "O_DIRECTORY")
    ):
        raise OSError("Profile updates require directory-relative filesystem operations")
    flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISDIR(opened.st_mode) or not os.path.samestat(opened, expected):
            raise ValueError("Profile directory changed during access")
        profile_directory_stat(root, expected)
        yield _ProfileDirectory(path, fd)
    finally:
        os.close(fd)


class Profile(NamedTuple):
    name: str
    max_projection_chars: int | None = None


_DEFAULT = Profile("full")


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate profile configuration field")
    return fields


def _profile(data: object) -> Profile:
    if not isinstance(data, dict) or set(data) != {"name", "max_projection_chars"}:
        raise ValueError("Unexpected profile fields")
    name, limit = data["name"], data["max_projection_chars"]
    if name == "full" and limit is None:
        return _DEFAULT
    if name == "compact" and type(limit) is int and 1 <= limit <= MAX_PROJECTION_CHARS:
        return Profile(name, limit)
    raise ValueError("Unsupported profile or projection limit")


def _checksum(data: dict) -> str:
    payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _read(root: Path, *, directory: _ProfileDirectory | None = None) -> tuple[Profile | None, Profile | None]:
    limit = _MAX_CONFIG_BYTES + 1
    raw = read_profile_config(root, limit) if directory is None else directory.read(limit)
    if raw is None:
        return None, None
    if len(raw) > _MAX_CONFIG_BYTES:
        raise ValueError("Profile configuration exceeds the size limit")
    record = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    if not isinstance(record, dict) or set(record) != {"schema_version", "active", "previous", "sha256"}:
        raise ValueError("Unexpected profile configuration fields")
    if type(record["schema_version"]) is not int or record["schema_version"] != 1:
        raise ValueError("Unsupported profile schema version")
    active = _profile(record["active"])
    previous = None if record["previous"] is None else _profile(record["previous"])
    if previous == active:
        raise ValueError("Previous profile must differ from active profile")
    if record.pop("sha256") != _checksum(record):
        raise ValueError("Profile configuration checksum mismatch")
    return active, previous


def load_profile(root: Path) -> Profile:
    """Resolve explicitly selected projection settings or the legacy default."""
    return _read(root)[0] or _DEFAULT


def _write(directory: _ProfileDirectory, active: Profile, previous: Profile | None) -> None:
    record = {"schema_version": 1, "active": active._asdict(),
              "previous": None if previous is None else previous._asdict()}
    record["sha256"] = _checksum(record)
    temporary = f".profile-{secrets.token_hex(16)}"
    descriptor = directory.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        directory.replace(temporary, PROFILE_PATH.name)
        temporary = None
    finally:
        if temporary is not None:
            try:
                directory.unlink(temporary)
            except FileNotFoundError:
                pass


def _status(record: tuple[Profile | None, Profile | None]) -> dict:
    configured, previous = record
    current = configured or _DEFAULT
    return {
        "active_profile": current.name,
        "source": PROFILE_PATH.as_posix() if configured else "default",
        "opt_in": current.name == "compact",
        "max_projection_chars": current.max_projection_chars,
        "previous_profile": None if previous is None else previous._asdict(),
        "security_core_intact": True,
        "security_core_scope": "profile_configuration",
    }


def _change(root: Path, selection: Profile | None) -> dict:
    path = root / PROFILE_PATH
    directory = profile_directory_stat(root)
    if directory is None:
        if selection is None:
            return _status((None, None))
        path.parent.mkdir(exist_ok=True)
        directory = profile_directory_stat(root)
        if directory is None:
            raise ValueError("Profile directory disappeared after creation")
    with _pin_profile_directory(root, directory) as pinned:
        lock = pinned.open(_PROFILE_LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
        lock_verified = False
        try:
            if pinned.verify_lock is not None:
                pinned.verify_lock(lock)
            lock_verified = True
            active, previous = _read(root, directory=pinned)
            expected = active, previous
            if selection is not None and selection != active:
                expected = selection, active
                _write(pinned, *expected)
            elif selection is None and active is not None:
                expected = previous, None
                if previous is None:
                    pinned.unlink(PROFILE_PATH.name)
                else:
                    _write(pinned, previous, None)
            saved = _read(root, directory=pinned)
            if saved != expected:
                raise ValueError("Re-read profile state differs from the requested change")
            return _status(saved)
        finally:
            os.close(lock)
            # Failed verification makes path-based cleanup unsafe as well.
            if lock_verified:
                pinned.unlink(_PROFILE_LOCK)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("status", "set", "verify", "rollback"):
        command = commands.add_parser(action)
        command.add_argument("--repo", type=Path, required=True, help="Exact Git worktree root")
        if action == "set":
            command.add_argument("--profile", choices=("full", "compact"), required=True)
            command.add_argument("--max-projection-chars", type=int)
    args = parser.parse_args(argv)
    try:
        root = args.repo.resolve(strict=True)
        if git_toplevel(str(root)) != root:
            raise ValueError("--repo must name the exact Git worktree root")
        if args.action == "set":
            limit = args.max_projection_chars
            if limit is None and args.profile == "compact":
                limit = MAX_PROJECTION_CHARS
            result = _change(root, _profile({"name": args.profile, "max_projection_chars": limit}))
        elif args.action == "rollback":
            result = _change(root, None)
        else:
            result = _status(_read(root))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"governance profile: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
