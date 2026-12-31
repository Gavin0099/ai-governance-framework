#!/usr/bin/env python3
"""Require completed Claude Code recovery reads after compaction."""

import json
import os
import sys


STATE_DIR = "artifacts/runtime/compact-recovery"
FILES = ("governance/SYSTEM_PROMPT.md", "PLAN.md", "memory/01_active_task.md")
RECOVERY_HEADING = r"[ \t]*#{1,6}[ \t]+2\.2\.1(?:\s|$)"
LOOKUPS = {"Read", "Grep", "Glob", "ToolSearch"}


def is_claude_transcript(value):
    if not isinstance(value, str):
        return False
    path = os.path.normpath(value.replace("\\", "/")).replace("\\", "/")
    if ".claude" in path.casefold().split("/")[:-1]:
        return True
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    if config:
        from pathlib import Path

        path = Path(os.path.abspath(path)).as_posix()
        directory = Path(os.path.abspath(config)).as_posix().rstrip("/")
        if os.name == "nt":
            path, directory = path.casefold(), directory.casefold()
        return path.startswith(directory + "/")
    return False


def state_path(root, sid):
    import re

    # Keep the lifecycle's safe session-id rules without importing closeout.
    if (not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}", sid)
            or sid.endswith(".")
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", sid, re.I)):
        return None
    return root / STATE_DIR / (sid + ".json")


def framework_prompt():
    from pathlib import Path

    return Path(__file__).resolve().parents[3] / FILES[0]


def eligible(path, name):
    import re

    if not path.is_file():
        return False
    if name != FILES[0]:
        try:
            return bool(path.stat().st_size)
        except FileNotFoundError:
            return False
    try:
        return re.search(r"(?m)^" + RECOVERY_HEADING, path.read_text(encoding="utf-8-sig")) is not None
    except (OSError, UnicodeError):
        return False


def required_files(root, worktree):
    paths = {}
    for name in FILES:
        choices = [str(base / name) for base in dict.fromkeys((root, worktree))
                   if eligible(base / name, name)]
        if choices:
            paths[name] = choices
    if FILES[0] not in paths:
        fallback = framework_prompt()
        if eligible(fallback, FILES[0]):
            paths = {fallback.as_posix(): [str(fallback)], **paths}
    return paths


def write_state(path, paths):
    from pathlib import Path
    from tempfile import NamedTemporaryFile

    if path.resolve() != path:
        raise ValueError("Recovery state path is redirected")
    if not paths:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.resolve() != path:
        raise ValueError("Recovery state path is redirected")
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(paths, stream)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def git_lookup(tool_input):
    import re

    if not isinstance(tool_input, dict) or tool_input.get("run_in_background"):
        return False
    command = tool_input.get("command")
    if not isinstance(command, str) or re.search(r"[;&|<>$\x60\r\n]", command):
        return False
    # Match only whole, read-only invocations, with an optional quoted worktree.
    return re.fullmatch(
        r"""git[ \t]+(?:-C[ \t]+(?:"[^"\\]*(?:\\[^"\\]+)*"|'[^']+'|[\w./:\\-]+)[ \t]+)?"""
        r"""(?:status(?:[ \t]+(?:--short|--branch|-sb))*|rev-parse[ \t]+(?:HEAD|--show-toplevel)"""
        r"""|branch[ \t]+--show-current|worktree[ \t]+list|log[ \t]+--oneline(?:[ \t]+-\d+)?)""",
        command.strip(" \t"),
    ) is not None


def path_key(path):
    import re

    path = path.replace("\\", "/")
    if os.name == "nt" or re.match(r"^[A-Za-z]:/", path):
        return os.path.normpath(path).replace("\\", "/").casefold()
    return os.path.normpath(path)


def observed_reads(calls, pending):
    import re

    if not isinstance(calls, list):
        return
    for call in calls:
        if not isinstance(call, dict) or call.get("tool_name") != "Read":
            continue
        tool_input = call.get("tool_input")
        path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
        if not isinstance(path, str):
            continue
        response = call.get("tool_response")
        if isinstance(response, list):
            response = "\n".join(block["text"] for block in response
                                 if isinstance(block, dict) and block.get("type") == "text"
                                 and isinstance(block.get("text"), str))
        if not isinstance(response, str) or not re.search(r"(?m)^[0-9]+\t", response):
            continue
        key = path_key(path)
        for name, choices in pending.items():
            if not any(key in (path_key(choice), path_key(os.path.realpath(choice)))
                       for choice in choices):
                continue
            if name in FILES[1:] or re.search(r"(?m)^[0-9]+\t" + RECOVERY_HEADING, response):
                yield name


def single_read(payload):
    """Normalize the native PostToolUse Read output for the shared checks."""
    if payload.get("tool_name") != "Read":
        return []
    response = payload.get("tool_response")
    if not isinstance(response, dict) or response.get("type") != "text":
        return []
    file = response.get("file")
    tool_input = payload.get("tool_input")
    requested = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file, dict) or not isinstance(requested, str):
        return []
    returned, content, start = file.get("filePath"), file.get("content"), file.get("startLine")
    if (not isinstance(returned, str) or not returned or not isinstance(content, str) or not content
            or type(start) is not int or start < 1):
        return []
    if (path_key(returned) != path_key(requested)
            and path_key(os.path.realpath(returned)) != path_key(os.path.realpath(requested))):
        return []
    text = "\n".join(f"{number}\t{line}" for number, line in enumerate(content.splitlines(), start))
    return [{**payload, "tool_response": text}]


def lock_state(stream):
    import errno
    from time import monotonic, sleep

    deadline = monotonic() + 1
    while True:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN) or monotonic() >= deadline:
                raise
            sleep(0.01)


def pending_files(path, root, fallback, names_in_order):
    from pathlib import Path

    if path.resolve() != path:
        raise ValueError("Recovery state path is redirected")
    try:
        pending = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(pending, dict) or not pending
                or any(name not in names_in_order or not isinstance(choices, list) or not choices
                       or any(not isinstance(choice, str) for choice in choices)
                       for name, choices in pending.items())):
            raise ValueError("Invalid recovery state")
    except FileNotFoundError:
        return {}, {}
    except (OSError, ValueError, RuntimeError):
        pending = required_files(root, root)

    existing = {}
    for name, choices in pending.items():
        file_name = name if name in FILES else FILES[0]
        paths = [choice for choice in choices if eligible(Path(choice), file_name)]
        if paths:
            existing[name] = paths
        elif name == FILES[0] and eligible(fallback, name):
            existing[fallback.as_posix()] = [str(fallback)]
    return pending, existing


def _deny_pre_tool_use(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def main():
    if len(sys.argv) != 3 or sys.argv[1] != "--project-root":
        return

    from pathlib import Path

    try:
        payload = json.loads(sys.stdin.buffer.read())
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return
        root = Path(sys.argv[2])
        path = state_path(root, payload.get("session_id"))
        if path is None or not is_claude_transcript(payload.get("transcript_path")):
            return
    except (OSError, ValueError, RuntimeError):
        return

    event = payload.get("hook_event_name")
    fallback = framework_prompt()
    names_in_order = (FILES[0], fallback.as_posix(), *FILES[1:])
    if event in ("PostToolBatch", "PostToolUse"):
        try:
            with os.scandir(path.parent) as entries:
                if not any(entry.name.endswith(".json") and entry.is_file(follow_symlinks=False)
                           for entry in entries):
                    return
            path.lstat()
            if path.resolve() != path:
                return
        except (OSError, ValueError, RuntimeError):
            return
        calls = payload.get("tool_calls") if event == "PostToolBatch" else single_read(payload)
        if event == "PostToolUse" and not calls:
            return
        # Single-read hooks can overlap. Re-read pending state under a stable
        # sidecar lock because the JSON file itself is replaced on each update.
        lock = path.with_suffix(".lock")
        try:
            if lock.resolve() != lock:
                raise ValueError("Recovery lock path is redirected")
            with lock.open("a+b", buffering=0) as stream:
                lock_state(stream)
                pending, existing = pending_files(path, root, fallback, names_in_order)
                seen = set(observed_reads(calls, existing))
                remaining = {name: choices for name, choices in existing.items() if name not in seen}
                if remaining != pending:
                    write_state(path, remaining)
        except (OSError, ValueError, RuntimeError):
            print("Could not update compact recovery state.", file=sys.stderr)
    elif event == "PreToolUse":
        tool = payload.get("tool_name")
        if isinstance(tool, str) and (tool in LOOKUPS or (
                tool == "Bash" and git_lookup(payload.get("tool_input")))):
            return
        lock = path.with_suffix(".lock")
        try:
            if lock.resolve() != lock:
                _deny_pre_tool_use("Compact recovery lock path is redirected. Restore the lock path, then retry.")
                return
            try:
                # lstat also detects a dangling recovery state symlink.
                path.lstat()
            except FileNotFoundError:
                return
            with lock.open("a+b", buffering=0) as stream:
                lock_state(stream)
                _, existing = pending_files(path, root, fallback, names_in_order)
        except (OSError, ValueError, RuntimeError):
            _deny_pre_tool_use("Cannot verify compact recovery state. Check the recovery lock and state, then retry.")
            return
        if not existing:
            return
        names = ", ".join(name for name in names_in_order if name in existing)
        _deny_pre_tool_use(f"Read {names}, then retry. If Read returns no text, use offset and limit.")


if __name__ == "__main__":
    main()
