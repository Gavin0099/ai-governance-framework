"""Codex SessionStart identity adapter with opt-in memory delivery; never runs closeout."""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from runtime_hooks.core._bound_session_start import establish_bound_session, git_toplevel, has_memory_delivery_opt_in


_root = git_toplevel
# Every source re-binds the same identity; resume and compact must keep firing.
SESSION_START_MATCHER = "^(startup|resume|clear|compact)$"


def run(payload: dict, project_root: Path) -> dict:
    if not isinstance(payload, dict) or payload.get("hook_event_name") != "SessionStart":
        raise ValueError("Expected a SessionStart payload")
    source = payload.get("source")
    if source not in {"startup", "clear", "resume", "compact"}:
        raise ValueError("Unsupported SessionStart source")
    return establish_bound_session(
        payload.get("session_id"), project_root, payload.get("cwd"),
        provider="codex", lock_name=".codex-start.lock",
        require_existing=source in {"resume", "compact"},
    )


FRAMEWORK_ROOT = Path(__file__).resolve().parents[3]
_PORTABLE_REL = re.compile(r"[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*")


def portable_framework_path(project_root: Path | None, framework_root: Path) -> str | None:
    """Framework checkout path relative to the consumer root, or None.

    A hook that names this relative path and resolves the repository root at
    run time carries no machine-, user- or clone-specific path, so the consumer
    can commit it (#288). Only plain path characters are accepted, so the path
    needs no quoting in either shell; anything else keeps the absolute form.
    """
    if project_root is None:
        return None
    try:
        rel = Path(framework_root).resolve().relative_to(Path(project_root).resolve()).as_posix()
    except (ValueError, OSError):
        return None
    if rel != "." and (not _PORTABLE_REL.fullmatch(rel) or ".." in rel.split("/")):
        return None
    return rel


# The resolved repository must itself declare Codex hooks. Without this, a hook
# run from inside a nested repository that has no .codex/hooks.json would run
# that repository's copy of the entry instead of the consumer's (#288 review).
POSIX_ROOT = (
    'repo_root="$(git rev-parse --show-toplevel)" && '
    '[ -f "$repo_root/.codex/hooks.json" ] && '
)


def windows_python_prologue(purpose: str) -> str:
    """Resolve the repository root and a Python at run time (no sys.executable)."""
    return (
        "$repo = git rev-parse --show-toplevel; "
        "if (-not (Test-Path (Join-Path $repo '.codex\\hooks.json'))) "
        "{ Write-Error 'The resolved repository has no .codex/hooks.json'; exit 1 }; "
        "$candidates = @((Join-Path $repo '.venv-ci\\Scripts\\python.exe'), "
        "(Join-Path $repo '.venv\\Scripts\\python.exe')); "
        "$python = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1; "
        "if (-not $python) { $python = (Get-Command python -ErrorAction SilentlyContinue).Source }; "
        f"if (-not $python) {{ Write-Error 'No Python interpreter found for {purpose}'; exit 1 }}; "
    )


def encode_powershell(script: str) -> str:
    return "powershell -NoProfile -EncodedCommand " + base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def portable_hook_payload(project_root: Path, framework_root: Path | None = None) -> dict | None:
    rel = portable_framework_path(project_root, framework_root if framework_root is not None else FRAMEWORK_ROOT)
    if not rel:
        return None
    entry = f"{rel}/runtime_hooks/adapters/codex/session_start.py"
    posix = POSIX_ROOT + f'python3 "$repo_root/{entry}" --project-root "$repo_root"'
    script = (
        windows_python_prologue("Codex SessionStart")
        + f'& $python "$repo/{entry}" --project-root $repo; exit $LASTEXITCODE'
    )
    return {"type": "command", "command": posix, "commandWindows": encode_powershell(script),
            "timeout": 30, "statusMessage": "Establishing governance session identity..."}


def hook_payload(project_root: Path, framework_root: Path | None = None) -> dict:
    """Absolute form, kept for a framework checkout outside the consumer and
    as an accepted existing binding."""
    entry = (framework_root / "runtime_hooks/adapters/codex/session_start.py").resolve() \
        if framework_root is not None else Path(__file__).resolve()
    args = [str(entry), "--project-root", str(project_root.resolve())]
    posix = "python3 " + shlex.join(args)
    def psquote(s: str) -> str:
        return "'" + s.replace("'", "''") + "'"
    script = "& " + psquote(sys.executable) + " " + " ".join(map(psquote, args)) + "; exit $LASTEXITCODE"
    windows = "powershell -NoProfile -EncodedCommand " + base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return {"type": "command", "command": posix, "commandWindows": windows,
            "timeout": 30, "statusMessage": "Establishing governance session identity..."}


def install(project_root: Path) -> dict:
    root = project_root.resolve()
    if _root(str(root)) != root:
        raise ValueError("Install at the Git project root")
    try:
        from governance_tools.codex_hook_trust_status import LINKED_WORKTREE_WARNING, linked_worktree_info
    except ImportError:
        warning = {}
    else:
        worktree = linked_worktree_info(root)
        warning = {**worktree, "warning": LINKED_WORKTREE_WARNING} if worktree["linked_worktree"] else {}
    path = root / ".codex/hooks.json"
    if not path.resolve().is_relative_to(root):
        raise ValueError("Hook configuration escapes project root")
    data = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    hooks = data.setdefault("hooks", {})
    groups = hooks.setdefault("SessionStart", [])
    if not isinstance(groups, list):
        raise ValueError("Invalid SessionStart configuration")
    portable = portable_hook_payload(root)
    expected = {"matcher": SESSION_START_MATCHER, "hooks": [portable or hook_payload(root)]}
    # An existing absolute binding for this checkout stays accepted; it is not rewritten.
    accepted = [expected, {"matcher": SESSION_START_MATCHER, "hooks": [hook_payload(root)]}]
    owned = []
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
            raise ValueError("Invalid SessionStart group")
        for h in group.get("hooks", []):
            if isinstance(h, dict) and "runtime_hooks/adapters/codex/session_start.py" in str(h.get("command", "")).replace("\\", "/"):
                owned.append(group)
    if owned:
        if len(owned) == 1 and owned[0] in accepted:
            return {"status": "already_installed", "path": str(path), **warning}
        raise ValueError("Existing SessionStart binding differs; review before replacing")
    groups.append(expected)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    result = {"status": "installed", "path": str(path), "portable": portable is not None, **warning}
    if portable is None:
        result["note"] = ("absolute paths: the framework checkout is outside the consumer or its path "
                          "needs shell quoting, so this hook is not portable to another machine or clone")
    return result


PLAN_MAX_CHARS = 1000
PLAN_TIMEOUT_SECONDS = 4


def _plan_context(root: Path) -> str:
    try:
        if not (root / "PLAN.md").is_file():
            return ""
        process = subprocess.run(
            [
                sys.executable, "-I", "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from governance_tools.plan_current_state import main; "
                "sys.stdout.reconfigure(encoding='utf-8'); sys.exit(main([]))",
                str(Path(__file__).resolve().parents[3]),
            ],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True,
            check=True, timeout=PLAN_TIMEOUT_SECONDS,
        )
        snapshot = process.stdout.decode("utf-8").replace("\r\n", "\n").strip()
        if snapshot.startswith("Current State\n") and len(snapshot) <= PLAN_MAX_CHARS:
            return snapshot
        return "PLAN: UNKNOWN (invalid or oversized snapshot)"
    except subprocess.TimeoutExpired:
        return "PLAN: UNKNOWN (timeout)"
    except Exception:
        return "PLAN: UNKNOWN (snapshot unavailable)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--enable-memory-delivery", action="store_true",
                        help="Deliver verified memory context (also enabled by AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY=1)")
    parser.add_argument("--memory-delivery-max-chars", type=int, default=600)
    args = parser.parse_args()
    try:
        result = install(args.project_root) if args.install else run(json.load(sys.stdin), args.project_root)
    except (ValueError, OSError, subprocess.SubprocessError, TypeError, AttributeError) as exc:
        print(json.dumps({"systemMessage": f"Governance SessionStart failed: {exc}"}))
        return 1
    output = {}
    if args.install and result.get("linked_worktree"):
        output = {key: result[key] for key in ("linked_worktree", "common_repo_root", "warning")}
    if not args.install and (args.enable_memory_delivery
                             or os.environ.get("AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY") == "1"
                             or has_memory_delivery_opt_in(Path(result["project_root"]), "codex")):
        # Keep optional imports and failure handling after mandatory identity binding.
        try:
            from runtime_hooks.core.memory_delivery import build_memory_delivery, format_platform_envelope

            delivery = build_memory_delivery(Path(result["project_root"]),
                                             session_id=None,
                                             max_chars=args.memory_delivery_max_chars)
            envelope = format_platform_envelope(delivery, "codex")
            inject = delivery["inject"] is True and bool(envelope)
            # The core exposes source in its data payload and cost as telemetry.
            source = delivery.get("source") or next(
                (line[len("source: "):] for line in delivery.get("payload", "").splitlines()
                 if line.startswith("source: ")), None,
            )
            result["memory_delivery"] = {
                "inject": inject,
                "reason": "empty_envelope" if delivery["inject"] is True and not envelope else delivery["reason"],
                "source": source,
                "self_cost": delivery.get("self_cost", delivery.get("telemetry", {})),
            }
            if inject:
                output = envelope
        except Exception as exc:
            # Memory delivery is optional; identity failures never reach this block.
            result["memory_delivery"] = {
                "inject": False, "reason": f"unexpected_error:{type(exc).__name__}",
                "source": None, "self_cost": {},
            }
    if not args.install:
        snapshot = _plan_context(Path(result["project_root"]))
        if snapshot:
            hook = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
            memory = hook.get("additionalContext", "")
            hook["additionalContext"] = f"{memory}\n\n{snapshot}" if memory else snapshot
    # Native hook stdout uses documented fields; detail goes to stderr for audit.
    print(json.dumps(result), file=sys.stderr)
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
