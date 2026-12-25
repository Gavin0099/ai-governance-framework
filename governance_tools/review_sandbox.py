"""Scope Claude review tools and run checks with one writable scratch directory.

An allowed test program can read elsewhere. A Codex reviewer has no read
restriction on hosts where every user can read the disk. Hard links are not
detected.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import stat
import sys
from pathlib import Path, PureWindowsPath


def _is_script_path(word: str) -> bool:
    if sys.platform == "win32" and re.fullmatch(r"/[cCeE](?:/[a-zA-Z0-9_.-]+)+", word):
        if any(part in (".", "..") for part in word[3:].split("/")):
            return False
        word = f"{word[1]}:{word[2:]}"
    path = Path(word)
    return path.is_absolute() and path.resolve() == Path(__file__).resolve()


_FRAMEWORK = Path(__file__).resolve().parents[1]
_SCOPE = _FRAMEWORK / "artifacts/runtime/review-scope.json"
_GUIDANCE = frozenset(_FRAMEWORK / name for name in (
    ".agent/roles/reviewer.md", ".agent/templates/review_report.md", "governance/REVIEW_CRITERIA.md",
))


def _ordinary(path):
    info = path.lstat()
    if (stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("Review scope may not contain links or reparse points")
    return stat.S_ISDIR(info.st_mode)


def _scope_root(path):
    path = path.absolute()
    for parent in (*reversed(path.parents), path):
        _ordinary(parent)
    root = path.resolve(strict=True)
    if (not root.is_dir() or root == root.parent or root.is_relative_to(_FRAMEWORK)
            or _FRAMEWORK.is_relative_to(root)):
        raise ValueError("Review scope must be a separate directory")
    pending = [root]
    while pending:
        pending.extend(child for child in pending.pop().iterdir() if _ordinary(child))
    return root


def _commands(values):
    if not isinstance(values, list) or any(
        not isinstance(value, list) or not value or any(not isinstance(word, str) for word in value)
        for value in values
    ):
        raise ValueError("Allowed commands must be JSON lists of strings")
    return values


def _scope_file():
    for path in (_SCOPE.parent.parent, _SCOPE.parent, _SCOPE):
        if path.exists() or path.is_symlink():
            _ordinary(path)
    return _SCOPE


def _scope(args):
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--root", type=Path)
    choice.add_argument("--clear", action="store_true")
    parser.add_argument("--allow-command", nargs="+")
    opts = parser.parse_args(args)
    try:
        path = _scope_file()
        if opts.clear:
            if opts.allow_command is not None:
                raise ValueError("Cannot allow commands when clearing scope")
            path.unlink(missing_ok=True)
        else:
            root = _scope_root(opts.root)
            commands = _commands([json.loads(value) for value in opts.allow_command or []])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"root": str(root), "allowed_commands": commands}), encoding="utf-8")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Review scope refused: {exc}", file=sys.stderr)
        return 2
    return 0


def _guard() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        scope = json.loads(_scope_file().read_text(encoding="utf-8"))
        if not isinstance(scope, dict) or scope.keys() != {"root", "allowed_commands"}:
            raise ValueError("Invalid review scope")
        configured = Path(scope["root"])
        if not configured.is_absolute():
            raise ValueError("Expected an absolute scope root")
        root = _scope_root(configured)
        allowed = _commands(scope["allowed_commands"])
        tool, data = payload["tool_name"], payload["tool_input"]
        if tool in ("Read", "Grep", "Glob"):
            path = Path(data["file_path" if tool == "Read" else "path"])
            if not path.is_absolute():
                raise ValueError("Expected an absolute review path")
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) and not (
                tool == "Read" and path == resolved and resolved in _GUIDANCE
            ):
                raise ValueError("Path is outside review scope")
            if tool == "Glob" or (tool == "Grep" and "glob" in data):
                pattern = data["pattern" if tool == "Glob" else "glob"]
                if (not isinstance(pattern, str) or not pattern
                        or PureWindowsPath(pattern).anchor or ".." in pattern):
                    raise ValueError("Pattern must stay inside review scope")
            return 0
        if tool != "Bash":
            raise ValueError("Tool is outside review scope")
        command = data["command"]
        if not isinstance(command, str) or any(char in command for char in "$`\0"):
            raise ValueError("Expected a shell command without substitutions")

        quote = None
        word_start = True
        escaped = False
        for char in command:
            if escaped:
                if char in "\r\n":
                    raise ValueError("Shell line continuations are forbidden")
                escaped = False
            elif char == "\\" and quote != "'":
                escaped = True
            elif quote:
                if char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char in ";&|<>()\n\r*?[]{}~" or (char == "#" and word_start):
                raise ValueError("Unquoted shell syntax is forbidden")
            word_start = char in " \t" and not (quote or escaped)

        words = shlex.split(command)
        if (len(words) < 7 or words[0] not in ("python", "python3")
                or words[1].startswith("-")
                or not _is_script_path(words[1])
                or words[2:4] != ["run", "--repo"] or not words[4]
                or words[5] != "--" or not words[6]):
            raise ValueError("Expected python <review_sandbox.py> run --repo R -- CMD...")
        if Path(words[4]).resolve(strict=True) != root or words[6:] not in allowed:
            raise ValueError("Repository and command must match the review scope")
    except Exception as exc:
        print(f"Review sandbox guard refused: {exc}", file=sys.stderr)
        return 2
    return 0


def _store_codex_install() -> str | None:
    if sys.platform != "win32":
        return None

    try:
        import subprocess

        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        if not powershell.is_absolute():
            return None
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-Command", "(Get-AppxPackage OpenAI.Codex).InstallLocation"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            shell=False,
            check=True,
        )
        return result.stdout.strip() or None
    except Exception:
        return None


def _is_repo(path: Path, repo: Path) -> bool:
    try:
        return path.resolve(strict=True) == repo
    except (OSError, RuntimeError):
        return False  # The repository is readable, so an unreadable folder is another one.


def _exclude_directory(path: Path, repo: Path | None, cwd: Path) -> bool:
    if not path.is_absolute():
        return True
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return True
    return resolved == cwd or (repo is not None and (
        resolved.is_relative_to(repo) or any(_is_repo(parent, repo) for parent in path.parents)))


def _is_local_launcher(launcher: Path, repo: Path, cwd: Path) -> bool:
    return (_exclude_directory(launcher.parent, repo, cwd)
            or _exclude_directory(launcher.resolve(strict=True).parent, repo, cwd))


def _ensure_codex_on_path(repo: Path | None = None) -> None:
    try:
        import shutil

        if shutil.which("codex"):
            return
        install = _store_codex_install()
        if not install:
            return
        codex_dir = Path(install) / "app" / "resources"
        if (not _exclude_directory(codex_dir, repo, Path.cwd().resolve())
                and (codex_dir / "codex.exe").is_file()):
            current_path = os.environ.get("PATH")
            os.environ["PATH"] = os.pathsep.join([str(codex_dir), current_path] if current_path else [str(codex_dir)])
    except Exception:
        # Discovery is best effort. The normal executable lookup still handles refusal.
        pass


def _run(repo: Path, command: list[str]) -> int:
    try:
        import hashlib
        import shutil
        import subprocess

        repo = repo.resolve(strict=True)
        if not repo.is_dir():
            raise ValueError("Repository path must be a directory")
        repo_key = hashlib.sha256(os.fsencode(os.path.normcase(str(repo)))).hexdigest()
        temp_base = next(
            (Path(value) for name in ("TEMP", "TMP", "TMPDIR")
             if (value := os.environ.get(name)) and Path(value).is_dir()),
            None,
        )
        if temp_base is None:
            if os.name == "nt" or not Path("/tmp").is_dir():
                raise ValueError("TEMP must name an existing directory")
            temp_base = Path("/tmp")
        scratch = temp_base.resolve() / f"governance-review-{repo_key}"
        if (scratch.resolve() != scratch or scratch.is_symlink()
                or scratch.is_relative_to(repo) or repo.is_relative_to(scratch)):
            raise ValueError("Scratch must be a separate, non-redirected directory")
        if any((parent / ".git").exists() or (parent / ".git").is_symlink()
               for parent in (scratch, *scratch.parents)):
            raise ValueError("Scratch must be outside all Git checkouts")

        sys.dont_write_bytecode = True
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from governance_tools.orchestrator_delivery import _sandbox

        cwd = Path.cwd().resolve(strict=True)
        os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
        os.environ["PATH"] = os.pathsep.join(
            entry for entry in os.environ.get("PATH", "").split(os.pathsep)
            if not _exclude_directory(Path(entry), repo, cwd)
        )
        _ensure_codex_on_path(repo)
        launcher = shutil.which("codex")
        if launcher is not None and _is_local_launcher(Path(launcher), repo, cwd):
            raise ValueError("Refusing a Codex launcher in the reviewed repository or current directory")
        executable = shutil.which(command[0])
        if executable is None:
            raise ValueError(f"Command is unavailable: {command[0]}")
        argv = _sandbox(repo, "git", [str(Path(executable).absolute()), *command[1:]], scratch=scratch)
        if _is_local_launcher(Path(argv[0]), repo, cwd):
            raise ValueError("Refusing a Codex launcher in the reviewed repository or current directory")
        scratch.mkdir(mode=0o700, exist_ok=True)
        env = os.environ.copy()
        env.update(dict.fromkeys(("REVIEW_SCRATCH", "TEMP", "TMP", "TMPDIR"), str(scratch)))
        return subprocess.run(argv, cwd=repo, env=env, check=False).returncode
    except Exception as exc:
        print(f"Review sandbox unavailable: {exc}. The native codex executable must be on PATH.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["guard"]:
        raise SystemExit(_guard())
    if args[:1] == ["scope"]:
        raise SystemExit(_scope(args[1:]))
    if len(args) >= 5 and args[:2] == ["run", "--repo"] and args[2] and args[3] == "--":
        raise SystemExit(_run(Path(args[2]), args[4:]))
    print("Usage: review_sandbox.py scope (--root R | --clear) | guard | run --repo R -- CMD...", file=sys.stderr)
    raise SystemExit(2)
