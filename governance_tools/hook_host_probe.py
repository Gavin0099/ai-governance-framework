"""Read-only identification of local hook hosts and their available schemas."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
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


def _binary_candidates(platform):
    name = EXECUTABLES[platform]
    override = os.environ.get(platform.upper() + "_BINARY")
    if override:
        # A missing explicit override still prevents fallback for the primary.
        yield shutil.which(override), "env"
    names = (name + ".exe", name + ".cmd", name + ".bat", name) if os.name == "nt" else (name,)
    for executable in names:
        if binary := shutil.which(executable):
            yield binary, "path"
    for directory in os.get_exec_path():
        for executable in names:
            if binary := shutil.which(str(Path(directory).absolute() / executable)):
                yield binary, "path"

    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        directories = [Path(appdata) / "npm"] if appdata and Path(appdata).is_absolute() else []
    else:
        directories = [Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
        if platform == "vscode" and sys.platform == "darwin":
            directories.append(Path("/Applications/Visual Studio Code.app/Contents/Resources/app/bin"))
    for directory in directories:
        for executable in names:
            if binary := shutil.which(str(directory / executable)):
                yield binary, "known_dir"

    layouts = {"claude": ("anthropic.claude-code-*", "resources/native-binary"),
               "codex": ("openai.chatgpt-*", "bin/*")}
    if platform not in layouts:
        return
    extension, layout = layouts[platform]
    directory = Path.home() / ".vscode/extensions"
    candidates = []
    extension_names = (name + ".exe", name) if os.name == "nt" else (name,)
    for executable in extension_names:
        for path in directory.glob(f"{extension}/{layout}/{executable}"):
            version = parse_version(path.parents[2].name)
            if version and path.is_file() and os.access(path, os.X_OK):
                candidates.append((version[0], version[1] is None, str(path)))
    for _, _, binary in sorted(candidates, reverse=True):
        yield binary, "vscode_extension"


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
    result = {"version": None, "events": None, "source": None, "entrypoints": []}
    errors = (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RuntimeError)
    seen = set()
    try:
        for index, (binary, kind) in enumerate(_binary_candidates(platform)):
            if not binary:
                continue
            path = Path(binary)
            try:
                resolved = path.resolve()
            except (OSError, RuntimeError, ValueError):
                resolved = path.absolute()
            if resolved in seen:
                continue
            seen.add(resolved)
            qualifier = path.parents[2].name if kind == "vscode_extension" else kind
            entry = {"id": f"{qualifier}:{len(seen)}", "source": path.name,
                     "source_kind": kind, "version": None, "executed": False}
            result["entrypoints"].append(entry)
            if index != 0:
                if kind == "vscode_extension":
                    match = _VERSION.search(qualifier)
                    entry["version"] = match[0] if match else None
                continue
            result["source"] = entry["source"]
            try:
                with tempfile.TemporaryDirectory(prefix="ag-hook-probe-") as sandbox:
                    entry["executed"] = True
                    lines = _run(binary, "--version", cwd=sandbox).splitlines()
                    match = _VERSION.search(lines[0]) if lines else None
                    if match:
                        entry["version"] = result["version"] = match[0]
                        if platform == "codex" and native_events:
                            result["events"] = _codex_events(binary, sandbox)
            except errors:
                continue
    except errors:
        pass
    return result


def probe_hosts(*, native_events=False):
    with ThreadPoolExecutor(max_workers=len(EXECUTABLES)) as pool:
        futures = {name: pool.submit(probe_host, name, native_events=native_events) for name in EXECUTABLES}
        return {name: future.result() for name, future in futures.items()}
