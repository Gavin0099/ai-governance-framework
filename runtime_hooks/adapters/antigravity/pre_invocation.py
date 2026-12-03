"""Guard bound Antigravity sessions and provide a first-invocation routing hint."""
from __future__ import annotations

import json
import sys
from pathlib import Path
import subprocess


def crosses_bound_workspace(payload: dict) -> bool:
    """Prevent a native resume from sending a governed session into another worktree."""
    cwd = payload.get("cwd")
    session_id = payload.get("conversationId")
    workspaces = payload.get("workspacePaths")
    if not isinstance(cwd, str) or not isinstance(session_id, str) or not isinstance(workspaces, list):
        return False
    cwd_path = Path(cwd)
    if not cwd_path.is_absolute():
        return False
    current = cwd_path.resolve()
    if all(isinstance(path, str) and Path(path).is_absolute() and Path(path).resolve() == current
           for path in workspaces):
        return False

    from runtime_hooks.core._bound_session_start import git_toplevel
    from runtime_hooks.core._canonical_closeout import read_session_envelope

    root = git_toplevel(str(current))
    envelope = read_session_envelope(session_id, root)
    if not envelope or envelope.get("provider") != "antigravity" or envelope.get("schema_version") != "1.1":
        return False
    for path in workspaces:
        if not isinstance(path, str) or not Path(path).is_absolute():
            return True
        # A descendant can have its own Git root, including a nested worktree.
        candidate = Path(path).resolve()
        if not candidate.is_relative_to(root):
            return True
        try:
            if candidate != root and git_toplevel(str(candidate)) != root:
                return True
        except (OSError, ValueError, subprocess.SubprocessError):
            return True
    return False


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Expected an object")
        # A supplied invocation number lets us avoid repeating the hint on
        # subsequent model steps. Some host versions omit the counter.
        number = payload.get("invocationNum", payload.get("invocationNumber"))
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        output = {}
        if crosses_bound_workspace(payload):
            output = {
                "terminationBehavior": "terminate",
                "injectSteps": [{"errorMessage": {"userMessage":
                    "This governed conversation is bound to a different worktree. Start a new conversation in this worktree."}}],
            }
        elif number is None or (type(number) is int and number == 0):
            from runtime_hooks.adapters.claude_code.model_route_hint import route_hint

            hint = route_hint(payload.get("lastUserInput"), platform="antigravity")
            if hint:
                output = {"injectSteps": [{"systemMessage": {"systemMessage": hint}}]}
        sys.stdout.buffer.write((json.dumps(output, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:  # noqa: BLE001 - optional hook must never block the host
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
