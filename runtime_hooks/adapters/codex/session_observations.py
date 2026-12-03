"""Record Codex model-attempt telemetry and advisory root-session endings."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import re
from subprocess import SubprocessError
import sys
from time import monotonic, sleep

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from runtime_hooks.adapters.shared_lifecycle_ext import _observation_target

EVENTS = {"SessionEnd": "session_end", "PostModelRequest": "post_model_request"}
_LABEL = re.compile(r"[A-Za-z0-9_.:/-]{1,160}")
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                 "output_tokens", "reasoning_output_tokens", "total_tokens")


def _label(value):
    return value if isinstance(value, str) and _LABEL.fullmatch(value) else None


def _natural(value):
    return value if type(value) is int and 0 <= value <= (2**63 - 1) else None


def _model_attempt(payload):
    model = _label(payload.get("model"))
    turn = _label(payload.get("turn_id"))
    status = payload.get("status")
    if model is None or turn is None or status not in ("completed", "failed", "cancelled"):
        raise ValueError("invalid Codex model attempt")
    usage = payload.get("token_usage")
    tokens = {field: count for field in _TOKEN_FIELDS
              if isinstance(usage, dict) and (count := _natural(usage.get(field))) is not None}
    attempt = _natural(payload.get("attempt_number"))
    kind = payload.get("kind")
    return {"turn_id": turn, "thread_id": _label(payload.get("thread_id")), "model": model,
            "request_id": _label(payload.get("request_id")),
            "attempt_number": attempt if attempt and attempt <= (2**32 - 1) else None,
            "kind": kind if kind in ("sampling", "foreground_compaction", "background_compaction") else None,
            "status": status, "error_present": bool(payload.get("error")),
            "token_usage": tokens or None}


def record(payload, root, event):
    if not isinstance(payload, dict) or payload.get("hook_event_name") != event:
        raise ValueError("unexpected Codex event")
    sid = payload.get("session_id")
    cwd = payload.get("cwd")
    root = root.resolve(strict=True)
    if not isinstance(sid, str) or not _SESSION.fullmatch(sid):
        raise ValueError("invalid session ID")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        raise ValueError("missing absolute working directory")
    directory = Path(cwd).resolve(strict=True)
    if not directory.is_dir() or not directory.is_relative_to(root):
        raise ValueError("working directory outside configured project")
    if directory != root:
        from runtime_hooks.core._bound_session_start import git_toplevel

        if git_toplevel(str(directory)) != root:
            raise ValueError("working directory belongs to a different Git project")
    if event == "SessionEnd":
        if payload.get("reason") != "other":
            raise ValueError("unsupported SessionEnd reason")
        details = {"reason": "other", "formal_closeout": False}
        filename = "session-lifecycle-events.jsonl"
    else:
        details = _model_attempt(payload)
        filename = "model-request-events.jsonl"
    runtime = root / "artifacts/runtime"
    observation_dir = runtime / "hook-observations" / sid
    if observation_dir.is_relative_to((runtime / "sessions").resolve()):
        raise ValueError("observation directory aliases the session registry")
    # Create each component only under an already verified parent. Resolving
    # missing Windows paths while another callback creates them can return
    # inconsistent results, so resolve the directory only after mkdir.
    parent = root
    for name in ("artifacts", "runtime", "hook-observations", sid):
        parent /= name
        parent.mkdir(exist_ok=True)
        if parent.resolve(strict=True) != parent:
            raise ValueError("observation directory redirects outside its binding")
    expected = parent / filename
    observation = {"timestamp": datetime.now(timezone.utc).isoformat(), "platform": "codex",
                   "session_id": sid, "event": EVENTS[event], **details}
    _append(root, sid, expected,
            (json.dumps(observation, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))


def _append(root, sid, path, line):
    # The Windows CRT's append mode can seek and write separately across
    # processes. A sidecar lock serializes both open and write; the OS releases
    # it on close or process termination. The same convention covers POSIX.
    session_registry = (root / "artifacts/runtime/sessions").resolve()
    lock = path.with_name(path.name + ".lock")
    if lock.is_relative_to(session_registry) or lock.resolve() != lock:
        raise ValueError("observation lock redirects outside its binding")
    deadline = monotonic() + 1
    while True:
        guard = None
        try:
            guard = lock.open("a+b", buffering=0)
            if os.name == "nt":
                import msvcrt

                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(guard.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError as exc:
            if guard is not None:
                guard.close()
            if exc.errno not in (errno.EACCES, errno.EAGAIN) or monotonic() >= deadline:
                raise
            sleep(0.01)
    with guard:
        if _observation_target(root, sid, path.name) != (path, path) or lock.resolve() != lock:
            raise ValueError("observation target changed")
        with path.open("ab", buffering=0) as stream:
            previous_size = stream.seek(0, os.SEEK_END)
            if stream.write(line) != len(line):
                stream.truncate(previous_size)
                raise OSError("short observation write")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--event", required=True, choices=tuple(EVENTS))
    parser.add_argument("--project-root", required=True, type=Path)
    args = parser.parse_args()
    try:
        record(json.load(sys.stdin.buffer), args.project_root, args.event)
    except (OSError, ValueError, RuntimeError, SubprocessError) as exc:
        error_type = type(exc).__name__
        errno_value = getattr(exc, "errno", None)
        print(f"Codex hook observation could not be recorded ({error_type}, errno={errno_value}).",
              file=sys.stderr)
        return 1
    print("{}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
