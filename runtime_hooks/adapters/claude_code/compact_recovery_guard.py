#!/usr/bin/env python3
"""Require completed Claude Code recovery reads after compaction."""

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
    import json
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


def main():
    if len(sys.argv) != 3 or sys.argv[1] != "--project-root":
        return
    try:
        raw = sys.stdin.buffer.read()
        with os.scandir(os.path.join(sys.argv[2], STATE_DIR)) as entries:
            if not any(entry.name.endswith(".json") and entry.is_file(follow_symlinks=False)
                       for entry in entries):
                return
    except OSError:
        return

    import json
    from pathlib import Path

    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return
        path = state_path(Path(sys.argv[2]), payload.get("session_id"))
        if path is None:
            return
        path.lstat()
        if path.resolve() != path or not is_claude_transcript(payload.get("transcript_path")):
            return
    except (OSError, ValueError, RuntimeError):
        return

    try:
        fallback = framework_prompt()
        names_in_order = (FILES[0], fallback.as_posix(), *FILES[1:])
        pending = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(pending, dict) or not pending
                or any(name not in names_in_order or not isinstance(choices, list) or not choices
                       or any(not isinstance(choice, str) for choice in choices)
                       for name, choices in pending.items())):
            raise ValueError("Invalid recovery state")
    except (OSError, ValueError, RuntimeError):
        root = Path(sys.argv[2])
        pending = required_files(root, root)
        if not pending:
            return

    event = payload.get("hook_event_name")
    if event not in ("PreToolUse", "PostToolBatch"):
        return

    existing = {}
    for name, choices in pending.items():
        file_name = name if name in FILES else FILES[0]
        paths = [choice for choice in choices if eligible(Path(choice), file_name)]
        if paths:
            existing[name] = paths
        elif name == FILES[0] and eligible(fallback, name):
            existing[fallback.as_posix()] = [str(fallback)]

    if event == "PostToolBatch":
        seen = set(observed_reads(payload.get("tool_calls"), existing))
        remaining = {name: choices for name, choices in existing.items() if name not in seen}
        if remaining != pending:
            try:
                write_state(path, remaining)
            except (OSError, ValueError, RuntimeError):
                print("Could not update compact recovery state.", file=sys.stderr)
    elif existing:
        tool = payload.get("tool_name")
        if isinstance(tool, str) and (tool in LOOKUPS or (
                tool == "Bash" and git_lookup(payload.get("tool_input")))):
            return
        names = ", ".join(name for name in names_in_order if name in existing)
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": f"Read {names}, then retry. If Read returns no text, use offset and limit.",
        }}))


if __name__ == "__main__":
    main()
