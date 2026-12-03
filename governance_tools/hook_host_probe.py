"""Read-only identification of local hook hosts and their available schemas."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


EXECUTABLES = {"codex": "codex", "claude": "claude", "copilot": "copilot",
               "antigravity": "agy", "vscode": "code"}
_VERSION = re.compile(r"(?<![\d.])(\d+)\.(\d+)\.(\d+)(?![\d.]+\d)"
                      r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                      r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


def parse_version(output):
    if not isinstance(output, str):
        return None
    match = _VERSION.search(output)
    if match is None:
        return None
    return tuple(map(int, match.group(1, 2, 3))), match[4]


def release_support(version, minimum):
    """A preview above a published stable floor is provisional at most."""
    parsed = parse_version(version)
    if parsed is None:
        return "UNKNOWN"
    numbers, prerelease = parsed
    if numbers < minimum or (numbers == minimum and prerelease):
        return "UNSUPPORTED"
    return "PRERELEASE_UNVERIFIED" if prerelease else "SUPPORTED"


def _binary(platform):
    name = EXECUTABLES[platform]
    override = os.environ.get(platform.upper() + "_BINARY")
    if override:
        return shutil.which(override)
    if os.name == "nt":
        for suffix in (".exe", ".cmd", ".bat"):
            binary = shutil.which(name + suffix)
            if binary:
                return binary
    binary = shutil.which(name)
    if binary or platform != "claude":
        return binary
    # Claude Code may be installed only as a VS Code extension.
    directory = Path.home() / ".vscode/extensions"
    paths = [*directory.glob("anthropic.claude-code-*/resources/native-binary/claude.exe"),
             *directory.glob("anthropic.claude-code-*/resources/native-binary/claude")]
    candidates = [(parse_version(path.parents[2].name), path) for path in paths if path.is_file()]
    candidates = [(version[0], str(path)) for version, path in candidates if version]
    return max(candidates, default=((), None))[1]


def _run(binary, *arguments, cwd):
    return subprocess.run([binary, *arguments], cwd=cwd, timeout=3, check=True,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def _codex_events(binary, cwd):
    _run(binary, "app-server", "generate-json-schema", "--experimental", "--out", cwd, cwd=cwd)
    schema = json.loads((Path(cwd) / "v2/HooksListResponse.json").read_text(encoding="utf-8"))
    events = schema["definitions"]["HookEventName"]["enum"]
    if not isinstance(events, list) or not events or any(
            not isinstance(event, str) or not re.fullmatch(r"[a-z][A-Za-z]+", event) for event in events):
        raise ValueError("invalid HookEventName enum")
    return frozenset(event[0].upper() + event[1:] for event in events)


def probe_host(platform, *, native_events=False):
    result = {"version": None, "events": None, "source": None}
    try:
        binary = _binary(platform)
        if not binary:
            return result
        result["source"] = Path(binary).name
        with tempfile.TemporaryDirectory(prefix="ag-hook-probe-") as sandbox:
            output = _run(binary, "--version", cwd=sandbox)
            match = _VERSION.search(output.splitlines()[0]) if output.splitlines() else None
            if match:
                result["version"] = match[0]
            if platform == "codex" and native_events and match:
                result["events"] = _codex_events(binary, sandbox)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    return result


def probe_hosts(*, native_events=False):
    with ThreadPoolExecutor(max_workers=len(EXECUTABLES)) as pool:
        futures = {name: pool.submit(probe_host, name, native_events=native_events) for name in EXECUTABLES}
        return {name: future.result() for name, future in futures.items()}
